"""Fetch the solicitation golden set from SAM.gov, pinned by SHA-256 (#70, docs/DATA.md).

Default: download each notice attachment the committed manifest pins and keep
it only if its SHA-256 matches. The attachment links need no API key, so
anyone can check that the committed PDFs are the ones SAM.gov published.

``--search``: list one year of active notices per NAICS code of the manifest
through the Get Opportunities Public API, one request per code (a personal
key without a SAM.gov role allows 10 requests a day). It needs
``DOC_INTAKE_SAM_API_KEY``; the candidates it writes are where the manifest's
selection started, under the rule in docs/DATA.md.
"""

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import cast

from pydantic import Field

from doc_intake.core.config import Settings
from doc_intake.core.result import StrictModel
from evals.solicitation import GOLDEN_DIR
from scripts.download import (
    ChecksumMismatchError,
    download_https,
    is_verified,
    sha256_hex,
    write_atomically,
)

MANIFEST_PATH = GOLDEN_DIR / "manifest.json"
SEARCH_URL = "https://api.sam.gov/opportunities/v2/search"
# The API rejects a postedFrom..postedTo range longer than one year.
_YEAR = timedelta(days=364)
_KEY_IN_URL = re.compile(r"(api_key=)[^&\"\s]+", re.IGNORECASE)

type JsonObject = dict[str, object]


class Notice(StrictModel, frozen=True):
    """One pinned attachment: the notice it belongs to and its exact bytes."""

    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    naics: str = Field(pattern=r"^\d{6}$")
    type: str
    file: str
    url: str = Field(pattern=r"^https://")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Manifest(StrictModel, frozen=True):
    naics: tuple[str, ...]
    notices: tuple[Notice, ...]


def load_manifest(path: Path) -> Manifest:
    return Manifest.model_validate_json(path.read_text(encoding="utf-8"))


def fetch(manifest: Manifest, out_dir: Path, download: Callable[[str], bytes]) -> None:
    """Write ``<id>.pdf`` for every notice whose downloaded bytes match the pin."""
    for notice in manifest.notices:
        path = out_dir / f"{notice.id}.pdf"
        if is_verified(path, notice.sha256):
            continue
        data = download(notice.url)
        if sha256_hex(data) != notice.sha256:
            raise ChecksumMismatchError(
                f"{notice.id}: {notice.file} is not the pinned file; SAM.gov changed it"
            )
        write_atomically(path, data)


def get_json(url: str) -> JsonObject:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed HTTPS URL
        return cast("JsonObject", json.load(response))


def search(
    codes: Sequence[str], key: str, today: date, get: Callable[[str], JsonObject]
) -> list[JsonObject]:
    """Every active notice posted in the last year under each NAICS code, one request each."""
    found: list[JsonObject] = []
    for code in codes:
        query = urllib.parse.urlencode(
            {
                "api_key": key,
                "postedFrom": (today - _YEAR).strftime("%m/%d/%Y"),
                "postedTo": today.strftime("%m/%d/%Y"),
                "ncode": code,
                "limit": "1000",
                "offset": "0",
            }
        )
        body = get(f"{SEARCH_URL}?{query}")
        notices = cast("list[JsonObject]", body.get("opportunitiesData") or [])
        total = body.get("totalRecords")
        if isinstance(total, int) and total > len(notices):
            raise ValueError(
                f"NAICS {code}: {total} notices, only {len(notices)} returned; page with offset"
            )
        found.extend(notices)
    return found


def redact(text: str, key: str) -> str:
    """``text`` without ``key`` in any form a URL echo can take."""
    for form in {key, urllib.parse.quote(key), urllib.parse.quote_plus(key)}:
        text = text.replace(form, "REDACTED")
    return _KEY_IN_URL.sub(r"\1REDACTED", text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--search", action="store_true", help="list candidates (needs the key)")
    parser.add_argument("--out", type=Path, default=Path(".cache/sam/candidates.json"))
    args = parser.parse_args(argv)
    manifest = load_manifest(MANIFEST_PATH)

    if not args.search:
        fetch(manifest, GOLDEN_DIR, download_https)
        print(f"{len(manifest.notices)} notices verified in {GOLDEN_DIR}")
        return 0

    secret = Settings().sam_api_key
    key = secret.get_secret_value().strip() if secret is not None else ""
    if not key:
        print("ERROR: set DOC_INTAKE_SAM_API_KEY in .env to search SAM.gov", file=sys.stderr)
        return 1
    found = search(manifest.naics, key, date.today(), get_json)
    # Returned links repeat the request's api_key: never write it.
    text = redact(json.dumps(found, indent=1, ensure_ascii=False), key)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"{len(found)} notices from {len(manifest.naics)} requests written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
