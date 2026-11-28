"""The solicitation golden set: 17 SAM.gov notice attachments, labeled by hand (#70).

Each ``<id>.pdf`` is the attachment as SAM.gov serves it (the id is the
notice's SAM.gov id) and ``<id>.json`` its golden record, read from the
document's own text under the solicitation pack's rules, never from SAM.gov's
metadata. Source, selection rule and what was left out: ``docs/DATA.md``.
"""

from pathlib import Path

GOLDEN_DIR = Path(__file__).parent / "golden" / "solicitation"


def golden_ids() -> list[str]:
    # The PDFs, not the JSON files: manifest.json shares the directory.
    return sorted(path.stem for path in GOLDEN_DIR.glob("*.pdf"))
