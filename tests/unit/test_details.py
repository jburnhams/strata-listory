import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import catalogue, details, mirror, providers, settings

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
JPG = b"\xff\xd8\xff\xe0" + b"0" * 20
SIDE = dict(
    asin="B004EVP6BY",
    title="Brave New World",
    authors=[dict(name="Aldous Huxley")],
    narrators=[dict(name="Michael York")],
    series=[dict(title="S", sequence="2")],
    publisher_name="Blackstone",
    release_date="2008-01-16",
    language="english",
    format_type="unabridged",
    runtime_length_min=480,
    publisher_summary="<p>Great <b>book</b> &amp; more</p>",
    rating=dict(overall_distribution=dict(display_average_rating="4.2", num_ratings=5556)),
    category_ladders=[dict(ladder=[dict(name="Fiction"), dict(name="Classics")]), dict(ladder=[dict(name="Fiction")])],
    product_images={"500": "https://img.example/c.jpg"},
    sample_url="https://s/x.mp3",
    ChapterInfo=dict(
        chapters=[
            dict(title="Opening", start_offset_sec=0, length_ms=10924),
            dict(title="Chapter 1", start_offset_sec=11, length_ms=1754094),
        ]
    ),
)


def book(tmp_path, name="Book", files=("01.mp3", "02.mp3"), sidecar=None, extra=()):
    d = tmp_path / name
    d.mkdir()
    for f in files:
        (d / f).write_bytes(b"audio" * 10)
    for f, data in extra:
        (d / f).write_bytes(data)
    if sidecar:
        (d / f"{name}.metadata.json").write_text(json.dumps(sidecar))
    return catalogue.add_book(title=name, path=str(d))


def test_sidecar_summary_is_read_and_cleaned(tmp_path):
    b = book(tmp_path, sidecar=SIDE)
    a = details.audible_summary(details.sidecar(b["path"]))
    assert (a["title"], a["authors"], a["narrators"], a["series"], a["runtime_minutes"]) == (
        "Brave New World",
        ["Aldous Huxley"],
        ["Michael York"],
        [dict(title="S", sequence="2")],
        480,
    )
    assert (
        a["summary"] == "Great book & more"
        and a["categories"] == ["Classics", "Fiction"]
        and (a["rating"], a["rating_count"]) == ("4.2", 5556)
    )
    assert (
        a["chapters"]
        == [dict(title="Opening", start_sec=0, length_sec=11), dict(title="Chapter 1", start_sec=11, length_sec=1754)]
        and a["cover_url"] == "https://img.example/c.jpg"
    )
    assert (
        details.audible_summary({})["title"] == ""
        and details.audible_summary(dict(product_images={}))["cover_url"] == ""
    )


def test_sidecar_beside_a_single_file_and_bad_files(tmp_path):
    f = tmp_path / "One.m4b"
    f.write_bytes(b"x")
    (tmp_path / "One.metadata.json").write_text(json.dumps(SIDE))
    assert details.sidecar(str(f))["asin"] == "B004EVP6BY"
    d = tmp_path / "D"
    d.mkdir()
    (d / "x.metadata.json").write_text("{bad")
    (d / "y.metadata.json").write_text("[1]")
    assert details.sidecar(str(d)) is None and details.sidecar(str(tmp_path / "none.m4b")) is None


def test_describe_lists_files_and_handles_a_missing_path(tmp_path, monkeypatch):
    monkeypatch.setattr(
        details, "probe", lambda files: dict(available=True, files_probed=2, complete=True, duration_seconds=100)
    )
    b = book(tmp_path, sidecar=SIDE)
    d = details.describe(b)
    assert (
        d["files"]["count"] == 2
        and d["files"]["total_bytes"] == 100
        and [f["name"] for f in d["files"]["list"]] == ["01.mp3", "02.mp3"]
        and d["audible"]["asin"] == "B004EVP6BY"
    )
    assert (
        d["probe"]["duration_seconds"] == 100
        and details.cached_probe(b["path"], details.audio_files(b["path"]))["duration_seconds"] == 100
    )
    monkeypatch.setattr(details, "probe", lambda files: 1 / 0)
    assert (
        details.cached_probe(b["path"], details.audio_files(b["path"]))["duration_seconds"] == 100
    )  # served from the cache, not probed again
    assert details.describe(catalogue.add_book(title="Hand entered")) == dict(
        path_exists=False, share_down=False, files=None, probe=None, audible=None
    )
    one = tmp_path / "one.mp3"
    one.write_bytes(b"x")
    assert details.audio_files(str(one)) == [str(one)]


def test_cover_prefers_folder_images_and_remembers_the_result(tmp_path):
    b = book(tmp_path, extra=[("other.jpg", JPG), ("cover.png", PNG), ("Icon.ico", b"ico")])
    p = details.cover(b)
    assert p == os.path.join(mirror.dir_for(b), "cover.png") and open(p, "rb").read() == PNG and details.cover(b) == p
    assert mirror.read_meta(b)["cover_source"] == "folder" and mirror.read_meta(b)["cover"] == "cover.png"
    b2 = book(tmp_path, "Other", extra=[("z.jpg", JPG), ("Icon.jpg", PNG)])
    assert details.cover(b2).endswith(".jpg")  # any picture, but not Icon
    b3 = book(tmp_path, "Text", extra=[("cover.jpg", b"not an image")])
    assert details.cover(b3) is None  # looks like a picture by name only
    b4 = catalogue.add_book(title="Nowhere", path=str(tmp_path / "missing"))
    assert (
        details.cover(b4) is None
        and details.cover(b4) is None
        and os.path.exists(os.path.join(settings.data_dir(), "covers", f"{b4['id']}.none"))
    )


def test_cover_for_a_loose_file_needs_a_picture_of_the_same_name(tmp_path):
    f = tmp_path / "Loose.mp3"
    f.write_bytes(b"x")
    (tmp_path / "Loose.jpg").write_bytes(JPG)
    (tmp_path / "Neighbour.jpg").write_bytes(PNG)
    assert open(details.cover(catalogue.add_book(title="Loose", path=str(f))), "rb").read() == JPG
    g = tmp_path / "Other.mp3"
    g.write_bytes(b"x")
    assert details.cover(catalogue.add_book(title="Other", path=str(g))) is None


def test_cover_falls_back_to_embedded_art_then_the_audible_url(tmp_path, monkeypatch):
    b = book(tmp_path, "Emb")
    monkeypatch.setattr(details, "_embedded", lambda files: JPG)
    assert open(details.cover(b), "rb").read() == JPG
    monkeypatch.setattr(details, "_embedded", lambda files: None)
    urls = []
    monkeypatch.setattr(details, "_download", lambda u: urls.append(u) or PNG)
    c = book(tmp_path, "Web", sidecar=SIDE)
    assert details.cover(c).endswith(".png") and urls == ["https://img.example/c.jpg"]
    d = book(tmp_path, "NoWeb")
    assert details.cover(d) is None and urls == ["https://img.example/c.jpg"]


def test_download_rules(monkeypatch, fake_urlopen, no_sleep):
    monkeypatch.setattr(details, "MIN_IMAGE_BYTES", 0)
    assert details._download("http://insecure/x.jpg") is None
    fake_urlopen.reply(PNG, b"<html>", *(OSError("down"),) * 4)
    assert (
        details._download("https://x/y.png") == PNG
        and details._download("https://x/y.png") is None
        and details._download("https://x/y.png") is None
    )


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_probe_and_embedded_cover_with_real_ffmpeg(tmp_path):
    img = tmp_path / "c.jpg"
    mp3 = tmp_path / "a.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=32x32", "-frames:v", "1", str(img)], check=True
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=d=2",
            "-i",
            str(img),
            "-map",
            "0",
            "-map",
            "1",
            "-c:a",
            "libmp3lame",
            "-id3v2_version",
            "3",
            "-metadata",
            "title=T",
            "-metadata",
            "artist=A",
            str(mp3),
        ],
        check=True,
    )
    p = details.probe([str(mp3), str(tmp_path / "missing.mp3")])
    assert (
        p["files_probed"] == 1
        and p["complete"] is False
        and p["duration_seconds"] == 2
        and p["tags"]["title"] == "T"
        and p["has_cover_art"]
        and p["codec"] == "mp3"
    )
    assert (
        details._image_kind(details._embedded([str(mp3)])) in (".jpg", ".png")
        and details._embedded([str(tmp_path / "missing.mp3")]) is None
    )
    assert details.probe([str(tmp_path / "missing.mp3")]) == dict(available=True, files_probed=0)


def test_probe_degrades_without_ffmpeg(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda n: None)
    assert details.probe(["x"]) == dict(available=False) and details._embedded(["x"]) is None


def with_suggestion(tmp_path, name, review, score, **sug):
    b = book(tmp_path, name)
    catalogue.set_suggestion(b["id"], dict(id="adb1", title=name, **sug), score)
    if review == "confirmed":
        catalogue.confirm(b["id"])
    return catalogue.get_book(b["id"])


def test_cover_last_resort_is_the_audiobookdb_match(tmp_path, monkeypatch):
    monkeypatch.setattr(details, "_embedded", lambda files: None)
    urls = []
    monkeypatch.setattr(details, "_download", lambda u: urls.append(u) or PNG)
    b = with_suggestion(tmp_path, "Known", "confirmed", 0.7, cover_url="https://cdn.example/h/large.jpg")
    assert details.cover(b).endswith(".png") and urls == ["https://cdn.example/h/large.jpg"]
    c = with_suggestion(tmp_path, "Likely", "suggested", 0.9, cover_url="https://cdn.example/l/large.jpg")
    assert details.cover(c) and urls[-1] == "https://cdn.example/l/large.jpg"
    d = with_suggestion(tmp_path, "Unsure", "suggested", 0.7, cover_url="https://cdn.example/u/large.jpg")
    assert details.cover(d) is None and len(urls) == 2  # a doubtful match could be the wrong book: no cover


class FakeProvider:
    def __init__(self, name, by_asin=None, cover=None, fail=False):
        self.name, self.asins, self.cover, self.fail, self.calls = name, by_asin or {}, cover, fail, []

    def unavailable(self):
        return None

    def by_asin(self, asin):
        self.calls.append(asin)
        if self.fail:
            raise providers.MatchError("503")
        return self.asins.get(asin)

    def cover_url(self, i):
        self.calls.append(i)
        return self.cover or ""


def test_covers_come_from_each_provider_in_turn_and_the_source_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(details, "_embedded", lambda files: None)
    got = {}
    monkeypatch.setattr(details, "_download", lambda u: got.setdefault(u, PNG if u.endswith("good.jpg") else None))
    a = FakeProvider("audnexus", {"B0AAAAAAA1": candidate_with("https://x/missing.png")})
    b = FakeProvider("audible", {"B0AAAAAAA1": candidate_with("https://x/good.jpg")})
    c = FakeProvider("audiobookdb", cover="https://x/other.jpg")
    monkeypatch.setattr(providers, "enabled", lambda names=None: [a, b, c])
    bk = with_suggestion(tmp_path, "Multi", "confirmed", 1.0, source="audiobookdb", asin="B0AAAAAAA1")
    p = details.cover(bk)
    assert (
        p == os.path.join(mirror.dir_for(bk), "cover.png")
        and mirror.read_meta(bk)["cover_source"] == "provider:audible"
    )  # the first provider whose image downloads
    assert list(got) == ["https://x/missing.png", "https://x/good.jpg"] and c.calls == [
        "adb1",
        "B0AAAAAAA1",
    ]  # audiobookdb looked up by id; its url tried after, but the earlier one worked


def candidate_with(url):
    from app.providers.base import candidate

    return candidate("x", cover_url=url)


def test_cover_url_is_looked_up_when_the_suggestion_has_none_and_outages_are_not_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(details, "_embedded", lambda files: None)
    monkeypatch.setattr(details, "_download", lambda u: PNG)
    src = FakeProvider("audiobookdb", cover="https://cdn.example/x/large.jpg")
    monkeypatch.setattr(providers, "enabled", lambda names=None: [src])
    assert details.cover(with_suggestion(tmp_path, "Old", "confirmed", 1.0, source="audiobookdb")) and src.calls == [
        "adb1"
    ]
    down = FakeProvider("audiobookdb", fail=True)
    monkeypatch.setattr(providers, "enabled", lambda names=None: [down])
    b = with_suggestion(tmp_path, "Later", "confirmed", 1.0, asin="B0AAAAAAA2", source="audiobookdb")
    assert details.cover(b) is None and not os.path.exists(
        os.path.join(settings.data_dir(), "covers", f"{b['id']}.none")
    )
    monkeypatch.setattr(providers, "enabled", lambda names=None: [src])
    assert details.cover(b)  # retried and found once the service is back
    c = with_suggestion(tmp_path, "Doubtful", "suggested", 0.5, cover_url="https://x/y.jpg")
    assert details.cover(c) is None  # only confirmed or likely matches may bring a cover


def test_covers_cached_before_the_mirror_are_moved_into_it(tmp_path):
    b = book(tmp_path, "Old cache")
    old = os.path.join(settings.data_dir(), "covers")
    os.makedirs(old, exist_ok=True)
    with open(os.path.join(old, f"{b['id']}.jpg"), "wb") as f:
        f.write(JPG)
    p = details.cover(b)
    assert (
        p == os.path.join(mirror.dir_for(b), "cover.jpg")
        and not os.path.exists(os.path.join(old, f"{b['id']}.jpg"))
        and mirror.read_meta(b)["cover_source"] == "cache"
    )


def test_tiny_images_are_not_covers(monkeypatch, fake_urlopen):
    fake_urlopen.reply(PNG, PNG + b"0" * 3000)
    assert (
        details._download("https://x/placeholder.png") is None and details._download("https://x/real.png") is not None
    )  # a 1x1 placeholder is under 2 KB


def test_open_library_covers_are_the_last_resort_and_only_for_confirmed_books(tmp_path, monkeypatch):

    monkeypatch.setattr(details, "_embedded", lambda files: None)
    got = []
    monkeypatch.setattr(
        details, "_download", lambda u: got.append(u) or (PNG if "covers.openlibrary.org" in u else None)
    )
    # a confirmed book with an ISBN-style ASIN and a matched work: the ISBN cover is tried first, then the work's cover
    b = book(tmp_path, "ISBN book")
    catalogue.update_book(b["id"], asin="024199215X", review="confirmed")
    catalogue.set_extra(b["id"], "openlibrary", dict(cover_url="https://covers.openlibrary.org/b/id/8231823-L.jpg"))
    c = details.cover(catalogue.get_book(b["id"]))
    assert (
        c.endswith(".png")
        and got == ["https://covers.openlibrary.org/b/isbn/024199215X-L.jpg?default=false"]
        and mirror.read_meta(b)["cover_source"] == "provider:openlibrary"
    )
    got.clear()
    monkeypatch.setattr(
        details, "_download", lambda u: got.append(u) or (PNG if "id/8231823" in u else None)
    )  # the ISBN has no cover: fall through to the work's
    d = book(tmp_path, "Work book")
    catalogue.update_book(d["id"], asin="B0NOTISBN", review="confirmed")
    catalogue.set_extra(d["id"], "openlibrary", dict(cover_url="https://covers.openlibrary.org/b/id/8231823-L.jpg"))
    assert details.cover(catalogue.get_book(d["id"])) and got == [
        "https://covers.openlibrary.org/b/id/8231823-L.jpg?default=false"
    ]
    got.clear()
    u = book(tmp_path, "Unconfirmed")
    catalogue.update_book(u["id"], asin="024199215X", review="suggested")
    assert (
        details.cover(catalogue.get_book(u["id"])) is None and got == []
    )  # printed-book covers only for books you have confirmed


def test_a_confirmed_book_is_matched_on_open_library_once_when_a_cover_is_wanted(tmp_path, monkeypatch):
    from app import enrich

    monkeypatch.setattr(details, "_embedded", lambda files: None)
    monkeypatch.setattr(details, "_download", lambda u: None)
    asked = []
    monkeypatch.setattr(
        enrich,
        "enrich_openlibrary",
        lambda book, ol=None: (
            asked.append(book["id"]) or catalogue.set_extra(book["id"], "openlibrary", dict(not_found=True))
        ),
    )
    b = book(tmp_path, "Ask")
    catalogue.update_book(b["id"], review="confirmed")
    assert details.cover(catalogue.get_book(b["id"])) is None and asked == [b["id"]]
    details.cover(catalogue.get_book(b["id"]))
    assert asked == [b["id"]]  # "not found" is remembered, not asked again
    monkeypatch.setattr(
        enrich,
        "enrich_openlibrary",
        lambda book, ol=None: (_ for _ in ()).throw(providers.MatchError("Open Library down")),
    )
    c = book(tmp_path, "Down")
    catalogue.update_book(c["id"], review="confirmed")
    assert details.cover(catalogue.get_book(c["id"])) is None and not os.path.exists(
        os.path.join(settings.data_dir(), "covers", f"{c['id']}.none")
    )  # an outage is retried, not remembered as "no cover"


def test_new_approved_ingest_match_retries_a_missing_cover(tmp_path, monkeypatch):
    from app.ingest import pipeline, store

    b = book(tmp_path, "New metadata")
    monkeypatch.setattr(details, "_embedded", lambda files: None)
    assert details.cover(b) is None
    rid = store.create(b["id"], {})
    for stage in ("inventory", "identity", "providers"):
        store.event(rid, stage, "done", data=dict(members=[b]))
    store.event(
        rid,
        "metadata",
        "done",
        data=dict(recording=dict(source="audible", cover_url="https://cdn.example/approved.jpg")),
    )
    pipeline._record_approval(store.get(rid), "metadata")
    urls = []
    monkeypatch.setattr(details, "_download", lambda url: urls.append(url) or PNG)
    assert details.cover(b).endswith(".png")
    assert urls == ["https://cdn.example/approved.jpg"]


def test_available_covers_only_checks_local_cache_and_mirror(tmp_path, monkeypatch):
    from pathlib import Path

    a = book(tmp_path, "Cached")
    b = book(tmp_path, "Mirrored")
    c = book(tmp_path, "Missing")
    cache = Path(settings.data_dir()) / "covers"
    cache.mkdir(exist_ok=True)
    (cache / f"{a['id']}.png").write_bytes(PNG)
    directory = Path(mirror.dir_for(b))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cover.jpg").write_bytes(JPG)
    monkeypatch.setattr(details, "cover", lambda _: pytest.fail("must not search or download covers"))
    original = mirror.dir_for

    def cached_folder(book, probe_source=True):
        assert not probe_source
        return original(book, probe_source=False)

    monkeypatch.setattr(mirror, "dir_for", cached_folder)
    from app.server.tasks import bootstrap

    bootstrap()
    assert details.available_cover_ids() == [a["id"], b["id"]]
    monkeypatch.setattr(mirror, "dir_for", lambda *a, **kw: pytest.fail("read must use database only"))
    assert details.available_cover_ids() == [a["id"], b["id"]]


def test_saved_description_reads_legacy_probe_and_local_metadata_without_inspecting_source(tmp_path, monkeypatch):
    from app import db

    b = catalogue.add_book(title="Offline", path=str(tmp_path / "Offline"))
    c = db.connect()
    with c:
        c.execute(
            "INSERT INTO match_cache VALUES (?,?,?)",
            (f"probe:{b['path']}:1:200:123", "2026-11-03", json.dumps(dict(duration_seconds=100, complete=True))),
        )
    c.close()
    folder = Path(mirror.dir_for(b, probe_source=False))
    folder.mkdir(parents=True, exist_ok=True)
    from app import read_models

    read_models.save("audible", b["id"], dict(title="Saved Audible title"))

    def forbidden(*a, **kw):
        raise AssertionError("lookup touched source")

    monkeypatch.setattr(details, "audio_files", forbidden)
    monkeypatch.setattr(details.fs, "reachable", forbidden)
    out = details.saved_description(b)
    assert out["probe"]["duration_seconds"] == 100 and out["audible"]["title"] == "Saved Audible title"
    assert out["files"] is None
