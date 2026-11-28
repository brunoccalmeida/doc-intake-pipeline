"""Solicitation pack schema: the fields the LLM must return for a SAM.gov notice (#70).

Inputs are JSON text, as a provider returns them, so these tests exercise the
same parsing path as production (``model_validate_json``).
"""

import json
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from doc_intake.packs.solicitation import SOLICITATION, Solicitation


def cited(value: object, quote: str) -> dict[str, Any]:
    return {
        "value": value,
        "citation": {"page": 1, "source": "text", "quote": quote},
        "reason": None,
    }


def empty(reason: str) -> dict[str, Any]:
    return {"value": None, "citation": None, "reason": reason}


def solicitation_json(**overrides: object) -> str:
    fields: dict[str, Any] = {
        "solicitation_number": cited("140A2327Q0314", "140A2327Q0314"),
        "notice_type": cited("solicitation", "This is a combined synopsis/solicitation"),
        "agency": cited("Department of the Interior", "The Department of the Interior (DOI)"),
        "naics_code": cited("337127", "NAICS Code 337127, Institutional Furniture"),
        "set_aside": empty("no set-aside stated in the text"),
        "response_due_date": cited("2026-12-04", "Quotes are due December 4, 2026"),
        "place_of_performance_state": cited("NM", "Albuquerque, NM 87104"),
        "title": cited("Classroom Furniture Replacement", "Classroom Furniture Replacement"),
    }
    fields.update(overrides)
    return json.dumps(fields)


def test_valid_solicitation_is_accepted() -> None:
    notice = Solicitation.model_validate_json(solicitation_json())
    assert notice.solicitation_number.value == "140A2327Q0314"
    assert notice.notice_type.value == "solicitation"
    assert notice.naics_code.value == "337127"
    assert notice.set_aside.value is None
    assert notice.response_due_date.value == date(2026, 12, 4)
    assert notice.place_of_performance_state.value == "NM"


def test_the_fields_are_the_solicitation_fields_in_order() -> None:
    # The order is the column order of the eval report and the batch output.
    assert list(Solicitation.model_fields) == [
        "solicitation_number",
        "notice_type",
        "agency",
        "naics_code",
        "set_aside",
        "response_due_date",
        "place_of_performance_state",
        "title",
    ]


@pytest.mark.parametrize("code", ["33712", "3371270", "33712A"])
def test_naics_code_is_six_digits(code: str) -> None:
    with pytest.raises(ValidationError, match="should match pattern"):
        Solicitation.model_validate_json(solicitation_json(naics_code=cited(code, code)))


def test_set_aside_is_a_sam_gov_code() -> None:
    # The codes of the Get Opportunities API's "Set-Aside Values" table, plus NONE.
    accepted = Solicitation.model_validate_json(
        solicitation_json(set_aside=cited("SBA", "100% Small Business Set-Aside"))
    )
    assert accepted.set_aside.value == "SBA"
    with pytest.raises(ValidationError, match="set_aside"):
        Solicitation.model_validate_json(
            solicitation_json(set_aside=cited("small business", "Small Business"))
        )


def test_notice_type_is_one_of_the_known_types() -> None:
    with pytest.raises(ValidationError, match="notice_type"):
        Solicitation.model_validate_json(solicitation_json(notice_type=cited("rfq", "RFQ")))


def test_state_is_a_two_letter_code() -> None:
    with pytest.raises(ValidationError, match="should match pattern"):
        Solicitation.model_validate_json(
            solicitation_json(place_of_performance_state=cited("New Mexico", "New Mexico"))
        )


def test_printed_fields_are_the_ones_copied_as_printed() -> None:
    assert SOLICITATION.printed == frozenset({"solicitation_number", "agency", "title"})
