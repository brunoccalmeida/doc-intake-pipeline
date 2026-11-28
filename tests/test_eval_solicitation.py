"""``uv run poe eval --suite solicitation``: SAM.gov notices, gated like the other sets (#70).

The documents are US federal notices posted publicly on SAM.gov, so the set
and its recordings are committed (``docs/DATA.md``); these tests point the
suite at a temporary recordings directory, so nothing is written there.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from doc_intake.core.config import Settings
from doc_intake.core.extract import extract
from doc_intake.core.ingest import ingest
from doc_intake.core.llm import LLMRequest, LLMResponse
from doc_intake.packs.solicitation import SOLICITATION
from evals import suites
from evals.readme import markers
from evals.recording import RecordingProvider, RecordingStore
from evals.run import run_eval
from evals.solicitation import GOLDEN_DIR
from scripts.run_eval import main

FIELDS = list(SOLICITATION.schema.model_fields)


class Answer:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            text=self.text, input_tokens=1_000, output_tokens=200, model="claude-opus-5-5"
        )


def first_id() -> str:
    return suites.SUITES["solicitation"].ids()[0]


@pytest.fixture
def solicitation(no_doc_intake_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The solicitation suite on one notice, recording into ``tmp_path``."""
    directory = tmp_path / "recordings"
    monkeypatch.setenv("DOC_INTAKE_PROVIDER", "claude")
    monkeypatch.setenv("DOC_INTAKE_CLAUDE_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("DOC_INTAKE_MAX_RETRIES", "2")
    one_id = first_id()

    def recordings_dir(_: Settings) -> Path:
        return directory

    one = replace(
        suites.SUITES["solicitation"], recordings_dir=recordings_dir, ids=lambda: [one_id]
    )
    monkeypatch.setitem(suites.SUITES, "solicitation", one)
    return directory


def record(directory: Path, answer: str) -> None:
    settings = Settings()
    provider = RecordingProvider(
        Answer(answer), RecordingStore(directory), provider=settings.provider, model=settings.model
    )
    run_eval(
        [first_id()],
        SOLICITATION,
        provider,
        golden_dir=GOLDEN_DIR,
        tessdata_dir=settings.tessdata_dir,
        run_id="recording",
        provider_name=settings.provider,
        document_suffix=".pdf",
    )


def golden_answer(**changes: object) -> str:
    golden = json.loads((GOLDEN_DIR / f"{first_id()}.json").read_text(encoding="utf-8"))
    for name, value in changes.items():
        golden[name]["value"] = value
    return json.dumps(golden)


def baseline(tmp_path: Path) -> None:
    content = {
        "documents": 1,
        "fields": dict.fromkeys(FIELDS, 1),
        "wrong_accepted": dict.fromkeys(FIELDS, 0),
    }
    (tmp_path / "baseline.json").write_text(json.dumps(content), encoding="utf-8")


def readme(tmp_path: Path) -> None:
    start, end = markers("solicitation")
    (tmp_path / "README.md").write_text(f"# Title\n\n{start}\nold\n{end}\n", encoding="utf-8")


def run(tmp_path: Path, *extra: str) -> int:
    return main(
        [
            "--suite",
            "solicitation",
            "--baseline",
            str(tmp_path / "baseline.json"),
            "--readme",
            str(tmp_path / "README.md"),
            "--report",
            str(tmp_path / "report.md"),
            *extra,
        ]
    )


def test_the_solicitation_suite_scores_the_committed_pdfs() -> None:
    suite = suites.SUITES["solicitation"]
    assert suite.pack is SOLICITATION
    assert suite.document_suffix == ".pdf"
    assert len(suite.ids()) == 17
    assert suite.golden_dir(Settings()) == GOLDEN_DIR
    assert suite.baseline.name == "baseline-solicitation.json"
    for document_id in suite.ids():
        assert (GOLDEN_DIR / f"{document_id}.pdf").is_file()


def test_every_golden_record_is_a_valid_solicitation() -> None:
    for document_id in suites.SUITES["solicitation"].ids():
        text = (GOLDEN_DIR / f"{document_id}.json").read_text(encoding="utf-8")
        SOLICITATION.schema.model_validate_json(text)


def test_replay_at_the_baseline_passes(solicitation: Path, tmp_path: Path) -> None:
    record(solicitation, golden_answer())
    baseline(tmp_path)
    readme(tmp_path)

    assert run(tmp_path, "--update-readme") == 0

    assert "**Gate: passed.**" in (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "per notice" in (tmp_path / "README.md").read_text(encoding="utf-8")


def test_an_invented_value_fails_the_gate_naming_the_field(
    solicitation: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A wrong NAICS code is the error that misroutes a notice to the wrong bidders.
    record(solicitation, golden_answer(naics_code="999999"))
    baseline(tmp_path)
    readme(tmp_path)

    assert run(tmp_path) == 1

    assert "naics_code: 0/1 correct, below the baseline of 1/1" in capsys.readouterr().err


@pytest.mark.parametrize("document_id", suites.SUITES["solicitation"].ids())
def test_every_golden_record_passes_the_pipeline_s_own_citation_checks(document_id: str) -> None:
    # The records are labeled by hand: each quote must be on the page it names
    # and each printed value inside its quote, the same checks a model's answer
    # meets, or a correct answer would be scored against a broken record.
    golden_text = (GOLDEN_DIR / f"{document_id}.json").read_text(encoding="utf-8")
    document = ingest(GOLDEN_DIR / f"{document_id}.pdf", tessdata_dir=Settings().tessdata_dir)

    result = extract(document, SOLICITATION, Answer(golden_text))

    assert result.review == []
    assert result.status == "ok"
    assert result.fields == SOLICITATION.schema.model_validate_json(golden_text)
