"""Every ``--pack`` name runs its own pack in every script that takes the option.

A script dispatches with one ``case`` per pack (docs/ARCHITECTURE.md D24). A
name added to ``PACK_NAMES`` without its ``case`` used to fall through to the
receipt pack in silence (D27); now it raises, and these tests fail first.
"""

import argparse
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import BaseModel

from doc_intake.core.extract import Pack
from doc_intake.core.llm import LLMProvider, LLMRequest, LLMResponse
from scripts import calibrate, extract_document, review_report, run_inbox
from scripts.packs import PACK_NAMES, UnknownPackError

NOTICE = Path("evals/golden/solicitation/026e6431f3e94c8a8689e823bcbd55c0.pdf")


def recorder(seen: list[str]) -> Callable[..., int]:
    """Stands in for a script's generic function, noting the pack it was given."""

    def record[S: BaseModel](pack: Pack[S], *args: object, **kwargs: object) -> int:
        seen.append(pack.name)
        return 0

    return record


@pytest.mark.parametrize("name", PACK_NAMES)
def test_the_inbox_run_takes_the_named_pack(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(run_inbox, "_run", recorder(seen))
    run_inbox.main(["inbox", "runs", "--pack", name])
    assert seen == [name]


@pytest.mark.parametrize("name", PACK_NAMES)
def test_calibration_takes_the_named_pack(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(calibrate, "_calibrate", recorder(seen))
    calibrate.main(["run", "--target", "0.02", "--out", "policy.json", "--pack", name])
    assert seen == [name]


@pytest.mark.parametrize("name", PACK_NAMES)
def test_the_review_report_takes_the_named_pack(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(review_report, "_report", recorder(seen))
    review_report.main(["run", "--pack", name])
    assert seen == [name]


@pytest.mark.parametrize("name", PACK_NAMES)
def test_an_extraction_takes_the_named_pack(
    name: str, no_doc_intake_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOC_INTAKE_PROVIDER", "claude")
    monkeypatch.setenv("DOC_INTAKE_CLAUDE_MODEL", "claude-opus-5-5")
    requests: list[LLMRequest] = []

    class Empty:
        """Answers any schema with every field empty."""

        def complete(self, request: LLMRequest) -> LLMResponse:
            requests.append(request)
            empty = {"value": None, "citation": None, "reason": "not printed"}
            text = json.dumps(dict.fromkeys(request.output_schema.model_fields, empty))
            return LLMResponse(text=text, input_tokens=1, output_tokens=1, model="claude-opus-5-5")

    def built(settings: object) -> LLMProvider:
        return Empty()

    monkeypatch.setattr(extract_document, "make_provider", built)
    extract_document.main(["--pack", name, str(NOTICE)])
    assert [request.schema_name for request in requests] == [name]


def test_a_pack_name_without_a_case_raises_instead_of_running_another_pack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_inbox, "add_pack_argument", _unknown_pack_argument)
    with pytest.raises(UnknownPackError, match="no dispatch for pack contract"):
        run_inbox.main(["inbox", "runs"])


def _unknown_pack_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pack", default="contract")
