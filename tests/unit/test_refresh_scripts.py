"""The timers' scripts (scripts/): what they run the app's code with, and that a replaced Open Library file is fetched again."""

import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scripts_that_import_the_app_are_given_its_library():
    command = load("appenv").python()
    assert command[:3] == ["uv", "run", "--no-project"] and sys.executable in command
    assert any(a.startswith("strata-python") for a in command)


def test_a_replaced_file_is_downloaded_again(monkeypatch, tmp_path):
    fetch = load("fetch_openlibrary")
    good = b"the whole file"
    files = [
        dict(name=f"ol_dump_{k}_2026-01-31.txt.gz", size=str(len(good)), sha1=hashlib.sha1(good).hexdigest())
        for k in fetch.KINDS
    ]
    monkeypatch.setattr(
        fetch.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(dict(files=files)).encode())
    )
    got = []

    def curl(args, check):
        got.append(args[-1])
        Path(args[-2]).write_bytes(b"wrong" if "deletes" in args[-1] and len(got) > len(fetch.KINDS) else good)

    monkeypatch.setattr(fetch.subprocess, "run", curl)
    monkeypatch.setattr(sys, "argv", ["fetch", "2026-01-31", "--directory", str(tmp_path)])
    (tmp_path / "works.txt.gz").write_bytes(b"half")  # published before it was whole
    (tmp_path / "authors.txt.gz.part").write_bytes(good + b"longer than the file")
    fetch.main()
    assert (tmp_path / "works.txt.gz").read_bytes() == good and len(got) == len(fetch.KINDS)
    assert (tmp_path / "authors.txt.gz").read_bytes() == good and not list(tmp_path.glob("*.part"))
    (tmp_path / "ratings.txt.gz").rename(tmp_path / "ratings.txt.gz.part")  # downloaded whole, not yet renamed
    fetch.main()
    assert (tmp_path / "ratings.txt.gz").read_bytes() == good and len(got) == len(fetch.KINDS)
    (tmp_path / "deletes.txt.gz").unlink()
    with pytest.raises(ValueError, match="afresh"):
        fetch.main()
    assert not (tmp_path / "deletes.txt.gz.part").exists()
