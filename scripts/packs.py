"""The ``--pack`` option every script that reads documents or their review takes.

The receipt pack is the default, so every documented command keeps its
meaning. Each script dispatches with one call per pack, not a lookup: ``Pack``
is invariant, so each call keeps its own schema type (docs/ARCHITECTURE.md D24).
"""

import argparse

from doc_intake.packs.invoice import INVOICE
from doc_intake.packs.receipt import RECEIPT
from doc_intake.packs.solicitation import SOLICITATION

DEFAULT_PACK = RECEIPT.name
PACK_NAMES = (RECEIPT.name, INVOICE.name, SOLICITATION.name)


class UnknownPackError(ValueError):
    """A pack name with no case in a script's dispatch: a bug, never a fallback.

    Falling back to a default pack would run the wrong schema in silence.
    """

    def __init__(self, name: str) -> None:
        super().__init__(f"no dispatch for pack {name}")


def add_pack_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pack",
        choices=PACK_NAMES,
        default=DEFAULT_PACK,
        help=f"the document type (default {DEFAULT_PACK})",
    )
