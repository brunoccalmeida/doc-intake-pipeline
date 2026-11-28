"""``uv run poe fetch-sam-golden``: the SAM.gov notices of the solicitation set (#70).

No network: downloads and searches are injected (AGENTS.md invariant 4).
"""

import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus, urlparse

import pytest

from evals.solicitation import GOLDEN_DIR
from scripts.download import ChecksumMismatchError, sha256_hex
from scripts.fetch_sam_golden import (
    MANIFEST_PATH,
    Manifest,
    fetch,
    load_manifest,
    main,
    search,
)

PDF = b"%PDF-1.7 a notice"
NOTICE_ID = "90d0ecd0617d416ab5bc2f5eb0812c1a"


def manifest(sha256: str = sha256_hex(PDF)) -> Manifest:
    return Manifest.model_validate(
        {
            "naics": ["337214"],
            "notices": [
                {
                    "id": NOTICE_ID,
                    "naics": "337214",
                    "type": "Solicitation",
                    "file": "Sol_1.pdf",
                    "url": "https://sam.gov/api/prod/opps/v3/opportunities/resources/files/f1/download",
                    "sha256": sha256,
                }
            ],
        }
    )


def test_fetch_writes_each_notice_once_its_checksum_matches(tmp_path: Path) -> None:
    urls: list[str] = []

    def download(url: str) -> bytes:
        urls.append(url)
        return PDF

    fetch(manifest(), tmp_path, download)

    assert (tmp_path / f"{NOTICE_ID}.pdf").read_bytes() == PDF
    assert urls == [manifest().notices[0].url]


def test_fetch_leaves_nothing_when_the_bytes_changed(tmp_path: Path) -> None:
    # SAM.gov can replace an attachment: the frozen set must not change silently.
    with pytest.raises(ChecksumMismatchError, match=NOTICE_ID):
        fetch(manifest(sha256="0" * 64), tmp_path, lambda _: PDF)
    assert list(tmp_path.iterdir()) == []


def test_fetch_skips_a_file_that_already_holds_the_pinned_bytes(tmp_path: Path) -> None:
    (tmp_path / f"{NOTICE_ID}.pdf").write_bytes(PDF)

    def download(url: str) -> bytes:
        raise AssertionError(f"downloaded {url}")

    fetch(manifest(), tmp_path, download)


def test_the_committed_manifest_pins_every_golden_pdf() -> None:
    pinned = load_manifest(MANIFEST_PATH)
    assert sorted(n.id for n in pinned.notices) == sorted(p.stem for p in GOLDEN_DIR.glob("*.pdf"))
    for notice in pinned.notices:
        assert sha256_hex((GOLDEN_DIR / f"{notice.id}.pdf").read_bytes()) == notice.sha256


def test_search_asks_one_year_of_notices_per_naics_code() -> None:
    asked: list[str] = []

    def get_json(url: str) -> dict[str, object]:
        asked.append(url)
        return {"totalRecords": 1, "opportunitiesData": [{"noticeId": "abc123"}]}

    found = search(["337214", "337127"], "k-test", date(2026, 11, 28), get_json)

    assert [n["noticeId"] for n in found] == ["abc123", "abc123"]
    assert len(asked) == 2  # a personal key allows few requests a day
    query = parse_qs(urlparse(asked[0]).query)
    assert urlparse(asked[0]).netloc == "api.sam.gov"
    assert query["ncode"] == ["337214"]
    assert query["api_key"] == ["k-test"]
    # The API rejects a posted range over one year.
    assert (query["postedFrom"], query["postedTo"]) == (["11/29/2025"], ["11/28/2026"])
    assert query["limit"] == ["1000"]


def test_search_without_a_key_fails_naming_the_variable(
    no_doc_intake_env: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--search", "--out", str(tmp_path / "candidates.json")]) == 1
    assert "DOC_INTAKE_SAM_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "candidates.json").exists()


def test_search_writes_candidates_without_the_key(
    no_doc_intake_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = "k secret/test"  # characters a URL encodes, so its echo can take any form
    monkeypatch.setenv("DOC_INTAKE_SAM_API_KEY", key)

    def answer(url: str) -> dict[str, object]:
        # SAM.gov repeats the request URL, api_key included, in each notice's links.
        links = [{"href": url}, {"href": f"https://sam.gov/x?API_KEY={quote(key)}"}]
        return {"opportunitiesData": [{"noticeId": "n1", "links": links, "note": key}]}

    monkeypatch.setattr("scripts.fetch_sam_golden.get_json", answer)
    out = tmp_path / "candidates.json"

    assert main(["--search", "--out", str(out)]) == 0

    written = out.read_text(encoding="utf-8")
    printed = capsys.readouterr().out
    for form in (key, quote(key), quote_plus(key)):
        assert form not in written
        assert form not in printed
    assert json.loads(written)[0]["noticeId"] == "n1"


def test_search_stops_when_the_answer_is_cut_at_the_page_limit() -> None:
    # One request returns at most 1000 notices: more would be dropped silently.
    def get_json(url: str) -> dict[str, object]:
        return {"totalRecords": 1500, "opportunitiesData": [{"noticeId": "n1"}]}

    with pytest.raises(ValueError, match="1500 notices"):
        search(["337214"], "k-test", date(2026, 11, 28), get_json)
