"""Ranking against criteria (#71): mandatory checks in code, preferences judged by the LLM.

Every test uses a scripted fake provider (AGENTS.md invariant 4).
"""

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from doc_intake.core.ingest import Document, PageText
from doc_intake.core.llm import LLMRequest, LLMResponse
from doc_intake.core.result import ExtractionResult
from doc_intake.match import (
    Criteria,
    CriteriaError,
    Notice,
    check_mandatory,
    judge,
    judge_pack,
    load_criteria,
    rank,
    ranking_rows,
    total,
)
from doc_intake.packs.solicitation import SOLICITATION, Solicitation

EXAMPLE = Path("deploy/criteria.example.toml")
TODAY = date(2026, 11, 28)

PAGE = (
    "COMBINED SYNOPSIS/SOLICITATION\n"
    "The Government requires laboratory benches and fume hoods.\n"
    "Delivery to one site: Building 12, Denver, CO."
)
DOCUMENT = Document(pages=(PageText(number=1, text=PAGE, source="text_layer", image=None),))

CRITERIA_TOML = """\
# A comment: TOML lets the client explain each criterion beside it.
[[mandatory]]
name = "small_business"
field = "set_aside"
one_of = ["SBA", "SBP"]

[[mandatory]]
name = "time_to_respond"
field = "response_due_date"
min_days_ahead = 14

[[preference]]
name = "lab_furniture"
criterion = "The requirement is for laboratory furniture or casework."
weight = 3

[[preference]]
name = "single_site"
criterion = "Everything is delivered to one site."
weight = 1
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "criteria.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def criteria(tmp_path: Path) -> Criteria:
    return load_criteria(write(tmp_path, CRITERIA_TOML), SOLICITATION)


def cited(value: object, quote: str, page: int = 1, source: str = "text") -> dict[str, Any]:
    return {
        "value": value,
        "citation": {"page": page, "source": source, "quote": quote},
        "reason": None,
    }


def empty(reason: str = "not printed") -> dict[str, Any]:
    return {"value": None, "citation": None, "reason": reason}


def notice(
    *, review: tuple[str, ...] = (), **overrides: dict[str, Any]
) -> ExtractionResult[Solicitation]:
    fields: dict[str, Any] = {name: empty() for name in Solicitation.model_fields}
    fields["set_aside"] = cited("SBA", "Total Small Business Set-Aside")
    fields["response_due_date"] = cited("2026-12-28", "Offers due December 28, 2026")
    fields.update(overrides)
    parsed = Solicitation.model_validate_json(json.dumps(fields))
    if review:
        errors = [f"{name}: quote not found on page 1" for name in review]
        return ExtractionResult[Solicitation](
            status="needs_review", fields=parsed, errors=errors, review=list(review)
        )
    return ExtractionResult[Solicitation](status="ok", fields=parsed)


@dataclass
class FakeProvider:
    replies: list[str]
    requests: list[LLMRequest] = field(default_factory=list[LLMRequest])

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        text = self.replies[min(len(self.requests), len(self.replies)) - 1]
        return LLMResponse(text=text, input_tokens=100, output_tokens=20, model="fake-1")


def judgment_json(**overrides: dict[str, Any]) -> str:
    scores: dict[str, Any] = {
        "lab_furniture": cited(5, "laboratory benches and fume hoods"),
        "single_site": cited(4, "Delivery to one site"),
    }
    scores.update(overrides)
    return json.dumps(scores)


# --- The criteria file -------------------------------------------------------


def test_the_documented_example_loads_against_the_solicitation_pack() -> None:
    criteria = load_criteria(EXAMPLE, SOLICITATION)
    assert criteria.mandatory
    assert criteria.preference


def test_a_criteria_file_reads_mandatory_checks_and_weighted_preferences(
    criteria: Criteria,
) -> None:
    assert [c.name for c in criteria.mandatory] == ["small_business", "time_to_respond"]
    assert [(p.name, p.weight) for p in criteria.preference] == [
        ("lab_furniture", 3),
        ("single_site", 1),
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '[[mandatory]]\nname = "x"\nfield = "budget"\none_of = ["A"]\n',
            "mandatory x: field budget is not in the solicitation schema",
        ),
        (
            '[[mandatory]]\nname = "x"\nfield = "set_aside"\none_of = ["SMALL"]\n',
            "mandatory x: SMALL is not a value of set_aside",
        ),
        (
            '[[mandatory]]\nname = "x"\nfield = "agency"\nmin_days_ahead = 3\n',
            "mandatory x: field agency does not hold a date",
        ),
        (
            '[[preference]]\nname = "a"\ncriterion = "c"\nweight = 1\n'
            '[[preference]]\nname = "a"\ncriterion = "d"\nweight = 2\n',
            "criterion a is declared twice",
        ),
        ("", "declare at least one criterion"),
    ],
)
def test_a_criteria_file_that_cannot_be_applied_fails_naming_the_problem(
    tmp_path: Path, text: str, message: str
) -> None:
    with pytest.raises(CriteriaError, match=message):
        load_criteria(write(tmp_path, text), SOLICITATION)


@pytest.mark.parametrize(
    "text",
    [
        # Name: a key of the judge's JSON answer, so an identifier.
        '[[preference]]\nname = "Lab furniture"\ncriterion = "c"\nweight = 1\n',
        '[[preference]]\nname = "a"\ncriterion = "c"\nweight = 0\n',
        '[[preference]]\nname = "a"\ncriterion = " "\nweight = 1\n',
        '[[mandatory]]\nname = "x"\nfield = "set_aside"\n',  # no check
        '[[mandatory]]\nname = "x"\nfield = "set_aside"\none_of = []\n',
        '[[preference]]\nname = "a"\ncriterion = "c"\nweight = 1\nwieght = 2\n',
        "[[preference]\n",  # not TOML
        # A name Pydantic reserves: it would fail only when the judge is built,
        # after every extraction was paid for (reviewer's finding).
        '[[preference]]\nname = "model_config"\ncriterion = "c"\nweight = 1\n',
        '[[preference]]\nname = "model_dump"\ncriterion = "c"\nweight = 1\n',
        '[[preference]]\nname = "json"\ncriterion = "c"\nweight = 1\n',  # hides a method
    ],
)
def test_a_malformed_criteria_file_fails_before_any_call(tmp_path: Path, text: str) -> None:
    with pytest.raises(CriteriaError, match=r"criteria\.toml"):
        load_criteria(write(tmp_path, text), SOLICITATION)


# --- Mandatory checks --------------------------------------------------------


def test_a_notice_meeting_each_mandatory_criterion_passes(criteria: Criteria) -> None:
    checks = check_mandatory(notice(), criteria, today=TODAY)
    assert [(c.criterion, c.verdict) for c in checks] == [
        ("small_business", "pass"),
        ("time_to_respond", "pass"),
    ]


def test_a_value_outside_the_allowed_set_fails_the_criterion(criteria: Criteria) -> None:
    checks = check_mandatory(
        notice(set_aside=cited("NONE", "full and open competition")), criteria, today=TODAY
    )
    assert checks[0].verdict == "fail"
    assert checks[0].value == "NONE"


def test_a_due_date_too_close_to_the_run_fails_the_criterion(criteria: Criteria) -> None:
    # 13 days ahead, one short of the 14 required; 14 itself passes.
    close = notice(response_due_date=cited("2026-12-11", "due 12/11/2026"))
    enough = notice(response_due_date=cited("2026-12-12", "due 12/12/2026"))
    assert check_mandatory(close, criteria, today=TODAY)[1].verdict == "fail"
    assert check_mandatory(enough, criteria, today=TODAY)[1].verdict == "pass"


def test_a_field_with_no_value_has_no_evidence_with_the_models_reason(
    criteria: Criteria,
) -> None:
    checks = check_mandatory(
        notice(set_aside=empty("no set-aside is stated")), criteria, today=TODAY
    )
    assert checks[0].verdict == "no_evidence"
    assert checks[0].status == "needs_review"
    assert checks[0].note == "no set-aside is stated"


def test_a_value_under_review_is_not_evidence_until_a_person_checks_it(
    criteria: Criteria,
) -> None:
    """A misread value could exclude a good notice or admit a bad one: neither is decided."""
    checks = check_mandatory(notice(review=("set_aside",)), criteria, today=TODAY)
    assert checks[0].verdict == "no_evidence"
    assert checks[0].value == "SBA"
    assert checks[0].note == "set_aside is under review: quote not found on page 1"


# --- The judge ---------------------------------------------------------------


def test_the_judge_asks_for_one_cited_score_per_preference(criteria: Criteria) -> None:
    provider = FakeProvider([judgment_json()])
    result = judge(DOCUMENT, criteria, provider)
    assert result.status == "ok"
    request = provider.requests[0]
    assert set(request.output_schema.model_fields) == {"lab_furniture", "single_site"}
    assert "The requirement is for laboratory furniture or casework." in request.instructions
    assert "5:" in request.instructions
    assert "1:" in request.instructions
    assert "extract fields" not in request.instructions  # the judge, not the extractor
    assert PAGE in request.prompt


def test_a_score_outside_the_scale_is_retried_then_the_judgment_fails(
    criteria: Criteria,
) -> None:
    provider = FakeProvider([judgment_json(lab_furniture=cited(7, "laboratory benches"))])
    result = judge(DOCUMENT, criteria, provider, max_retries=1)
    assert result.status == "failed"
    assert len(provider.requests) == 2
    assert any(error.startswith("lab_furniture.value") for error in result.errors)


def test_a_score_whose_quote_is_not_in_the_document_goes_to_review(
    criteria: Criteria,
) -> None:
    provider = FakeProvider([judgment_json(single_site=cited(5, "ships to one depot"))])
    result = judge(DOCUMENT, criteria, provider)
    assert result.status == "needs_review"
    assert result.review == ["single_site"]


def test_a_preference_the_document_says_nothing_about_has_no_score_and_a_reason(
    criteria: Criteria,
) -> None:
    provider = FakeProvider([judgment_json(single_site=empty("no delivery terms"))])
    result = judge(DOCUMENT, criteria, provider)
    assert result.status == "ok"
    assert result.fields is not None
    assert result.fields.model_dump()["single_site"]["value"] is None


def test_without_preferences_there_is_nothing_to_judge(tmp_path: Path) -> None:
    only = load_criteria(
        write(tmp_path, '[[mandatory]]\nname = "x"\nfield = "set_aside"\none_of = ["SBA"]\n'),
        SOLICITATION,
    )
    with pytest.raises(ValueError, match="no preferences to judge"):
        judge_pack(only)


# --- Total and ranking -------------------------------------------------------


def judged(criteria: Criteria, reply: str) -> ExtractionResult[Any]:
    return judge(DOCUMENT, criteria, FakeProvider([reply]))


def test_the_total_is_the_weighted_mean_of_scores_on_a_0_to_100_scale(
    criteria: Criteria,
) -> None:
    # (3 * (5-1)/4 + 1 * (2-1)/4) / 4 * 100 = 81.25
    result = judged(criteria, judgment_json(single_site=cited(2, "Delivery to one site")))
    assert total(result, criteria) == Decimal("81.25")


def test_a_preference_without_evidence_counts_as_the_lowest_score(
    criteria: Criteria,
) -> None:
    """Absence of evidence never counts as a fit; it counts as no fit."""
    result = judged(criteria, judgment_json(lab_furniture=empty("no product named")))
    # (3 * 0 + 1 * (4-1)/4) / 4 * 100 = 18.75
    assert total(result, criteria) == Decimal("18.75")


def test_a_failed_judgment_has_no_total(criteria: Criteria) -> None:
    failed = ExtractionResult[Any](status="failed", errors=["lab_furniture.value: bad"])
    assert total(failed, criteria) is None


def make_notice(criteria: Criteria, file: str, result: Any, reply: str | None) -> Notice:
    checks = check_mandatory(result, criteria, today=TODAY) if result.fields else ()
    return Notice(
        file=file,
        extracted=result.fields is not None,
        checks=checks,
        judgment=None if reply is None else judged(criteria, reply),
    )


def test_notices_rank_eligible_by_total_then_unverified_then_excluded_then_failed(
    criteria: Criteria,
) -> None:
    low = judgment_json(lab_furniture=cited(1, "laboratory benches"))
    high = judgment_json()
    notices = [
        make_notice(
            criteria, "a-failed.pdf", ExtractionResult[Any](status="failed", errors=["x"]), None
        ),
        make_notice(
            criteria, "b-excluded.pdf", notice(set_aside=cited("NONE", "unrestricted")), None
        ),
        make_notice(criteria, "c-unverified.pdf", notice(set_aside=empty()), high),
        make_notice(criteria, "d-low.pdf", notice(), low),
        make_notice(criteria, "e-high.pdf", notice(), high),
    ]
    ranked = rank(notices, criteria)
    assert [(r.position, r.notice.file, r.standing) for r in ranked] == [
        (1, "e-high.pdf", "eligible"),
        (2, "d-low.pdf", "eligible"),
        (3, "c-unverified.pdf", "unverified"),
        (None, "b-excluded.pdf", "excluded"),
        (None, "a-failed.pdf", "failed"),
    ]


def test_ties_and_failed_judgments_order_predictably(criteria: Criteria) -> None:
    # The failed judgment comes first by name and the lowest total is 0.00, so
    # only the rule "a failed judgment goes last" puts it last.
    lowest = judgment_json(
        lab_furniture=cited(1, "laboratory benches"), single_site=cited(1, "Delivery to one site")
    )
    notices = [
        make_notice(criteria, "a.pdf", notice(), "not json"),
        make_notice(criteria, "d.pdf", notice(), lowest),
        make_notice(criteria, "c.pdf", notice(), judgment_json()),
        make_notice(criteria, "b.pdf", notice(), judgment_json()),
    ]
    assert [r.notice.file for r in rank(notices, criteria)] == ["b.pdf", "c.pdf", "d.pdf", "a.pdf"]


def test_a_total_resting_on_a_score_under_review_is_under_review(criteria: Criteria) -> None:
    """Filtering the total rows must not hide a rank that rests on an unchecked quote."""
    reply = judgment_json(lab_furniture=cited(5, "ships lab casework"))
    rows = list(
        ranking_rows(rank([make_notice(criteria, "x.pdf", notice(), reply)], criteria), criteria)
    )
    total_row = rows[-1]
    assert total_row["score"] == "93.75"  # still counted, and shown with why it is unchecked
    assert total_row["status"] == "needs_review"
    assert total_row["note"] == "score of lab_furniture under review"


def test_the_sheet_has_one_row_per_criterion_and_a_total_row_per_notice(
    criteria: Criteria,
) -> None:
    ranked = rank(
        [
            make_notice(criteria, "ok.pdf", notice(), judgment_json()),
            make_notice(criteria, "out.pdf", notice(set_aside=cited("NONE", "unrestricted")), None),
        ],
        criteria,
    )
    rows = list(ranking_rows(ranked, criteria))
    assert [(r["file"], r["kind"], r["criterion"]) for r in rows] == [
        ("ok.pdf", "mandatory", "small_business"),
        ("ok.pdf", "mandatory", "time_to_respond"),
        ("ok.pdf", "preference", "lab_furniture"),
        ("ok.pdf", "preference", "single_site"),
        ("ok.pdf", "total", ""),
        ("out.pdf", "mandatory", "small_business"),
        ("out.pdf", "mandatory", "time_to_respond"),
        ("out.pdf", "total", ""),
    ]
    lab = rows[2]
    assert lab["rank"] == "1"
    assert lab["score"] == "5"
    assert lab["weight"] == "3"
    assert lab["quote"] == "laboratory benches and fume hoods"
    assert lab["status"] == "accepted"
    assert rows[4]["score"] == "93.75"  # (3 * 1 + 1 * 0.75) / 4 * 100
    excluded_total = rows[7]
    assert excluded_total["standing"] == "excluded"
    assert excluded_total["rank"] == ""
    assert excluded_total["note"] == "excluded by small_business; not judged"


def test_a_failed_judgment_is_a_row_for_review_naming_the_errors(criteria: Criteria) -> None:
    ranked = rank([make_notice(criteria, "x.pdf", notice(), "not json")], criteria)
    rows = list(ranking_rows(ranked, criteria))
    total_row = rows[-1]
    assert total_row["kind"] == "total"
    assert total_row["score"] == ""
    assert total_row["status"] == "needs_review"
    assert total_row["note"].startswith("judgment failed:")
