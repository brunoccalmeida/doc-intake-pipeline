"""Rank documents against a client's criteria, with a cited verdict per criterion (#71).

A criteria file (TOML, ``deploy/criteria.example.toml``) declares two kinds of
criterion (docs/ARCHITECTURE.md D28):

- **mandatory**: a check in code on one extracted field, either "the value is
  one of these" or "the date is at least N days after the run". A notice that
  fails one is excluded, naming the criterion, and is not judged: nothing is
  paid for it. A field with no value, or one still under review, is no
  evidence either way, so the notice is kept, ranked below the notices that
  pass everything, for a person to check;
- **preference**: a sentence the LLM judges on a fixed 1-5 scale, each score
  with the quoted passage it rests on, or ``null`` with a reason when the
  document says nothing about it. The judge runs on the extraction engine, so
  its answer is validated, retried and its quotes checked like any field.

Each preference carries a weight. A notice's total is the weighted mean of
its scores mapped to 0-100 (score 1 is 0, score 5 is 100); a preference with
no evidence counts as the lowest score, so silence never counts as a fit.
"""

import tomllib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    create_model,
    field_validator,
    model_validator,
)

from doc_intake.core.extract import Pack, extract
from doc_intake.core.ingest import Document
from doc_intake.core.llm import LLMProvider
from doc_intake.core.result import (
    Citation,
    ExtractedField,
    ExtractionResult,
    NonBlankText,
    StrictModel,
    is_field,
)

# A criterion's name is a key of the judge's JSON answer and a column value in
# the sheet: an identifier, so no provider rejects it as a property name.
type CriterionName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
type Score = Literal[1, 2, 3, 4, 5]


class OneOf(StrictModel, frozen=True):
    """Mandatory: the field's value is one of ``one_of``."""

    name: CriterionName
    field: str
    one_of: Annotated[tuple[str, ...], Field(min_length=1)]


class DaysAhead(StrictModel, frozen=True):
    """Mandatory: the field's date is at least ``min_days_ahead`` days after the run."""

    name: CriterionName
    field: str
    min_days_ahead: Annotated[int, Field(ge=0, strict=True)]


type Mandatory = OneOf | DaysAhead


class Preference(StrictModel, frozen=True):
    """A sentence the judge scores, and how much it weighs in the total."""

    name: CriterionName
    criterion: NonBlankText
    weight: Annotated[int, Field(ge=1, strict=True)]

    @field_validator("name")
    @classmethod
    def _not_reserved(cls, name: str) -> str:
        # The name becomes a field of the judge's model, built after every
        # extraction is paid for: Pydantic rejects the model_ prefix there, and
        # a name such as json or copy would hide a method of the model.
        if name.startswith("model_") or hasattr(BaseModel, name):
            raise ValueError(f"{name} is reserved by Pydantic: choose another preference name")
        return name


class Criteria(StrictModel, frozen=True):
    """A criteria file as read: ``[[mandatory]]`` and ``[[preference]]`` tables."""

    mandatory: tuple[Mandatory, ...] = ()
    preference: tuple[Preference, ...] = ()

    @model_validator(mode="after")
    def _named_once_and_not_empty(self) -> Self:
        names = [c.name for c in self.mandatory] + [p.name for p in self.preference]
        if not names:
            raise ValueError("declare at least one criterion")
        for name in names:
            if names.count(name) > 1:
                raise ValueError(f"criterion {name} is declared twice")
        return self


class CriteriaError(ValueError):
    """A criteria file that cannot be read or applied to the run's pack."""


def load_criteria[S: BaseModel](path: Path, pack: Pack[S]) -> Criteria:
    """Read ``path`` and check it against ``pack``: every problem stops the run here.

    Fail fast: a typo in a field name or a set-aside code would otherwise
    exclude every notice, or none, after paying for each one.
    """
    try:
        with path.open("rb") as file:
            criteria = Criteria.model_validate(tomllib.load(file))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise CriteriaError(f"{path}: {error}") from error
    for criterion in criteria.mandatory:
        problem = _mandatory_problem(criterion, pack)
        if problem is not None:
            raise CriteriaError(f"{path}: mandatory {criterion.name}: {problem}")
    return criteria


def _mandatory_problem[S: BaseModel](criterion: Mandatory, pack: Pack[S]) -> str | None:
    adapter = _value_adapter(pack.schema, criterion.field)
    if adapter is None:
        return f"field {criterion.field} is not in the {pack.name} schema"
    match criterion:
        case OneOf():
            for value in criterion.one_of:
                try:
                    adapter.validate_python(value)
                except ValidationError:
                    return f"{value} is not a value of {criterion.field}"
        case DaysAhead():
            if not _holds_a_date(adapter):
                return f"field {criterion.field} does not hold a date"
    return None


def _value_adapter(schema: type[BaseModel], name: str) -> TypeAdapter[object] | None:
    """A validator for the value of field ``name``; None when it is not an extracted field."""
    info = schema.model_fields.get(name)
    annotation = None if info is None else info.annotation
    if not (isinstance(annotation, type) and issubclass(annotation, ExtractedField)):
        return None
    value = annotation.model_fields["value"].annotation
    return None if value is None else TypeAdapter[object](value)


def _holds_a_date(adapter: TypeAdapter[object]) -> bool:
    try:
        return isinstance(adapter.validate_python(date(2000, 1, 1)), date)
    except ValidationError:
        return False


# --- Mandatory checks --------------------------------------------------------

type Verdict = Literal["pass", "fail", "no_evidence"]
type RowStatus = Literal["accepted", "needs_review"]


@dataclass(frozen=True, slots=True)
class MandatoryCheck:
    """One mandatory criterion on one notice, with the value and citation it rests on."""

    criterion: str
    field: str
    verdict: Verdict
    status: RowStatus
    value: str
    citation: Citation | None
    note: str


def check_mandatory[S: BaseModel](
    result: ExtractionResult[S], criteria: Criteria, *, today: date
) -> tuple[MandatoryCheck, ...]:
    """Each mandatory criterion on an extracted notice; ``today`` is the run's date."""
    if result.fields is None:
        raise ValueError("a failed extraction has no fields to check")
    problems = dict(error.split(": ", 1) for error in result.errors)
    checks: list[MandatoryCheck] = []
    for criterion in criteria.mandatory:
        extracted = getattr(result.fields, criterion.field)
        if not is_field(extracted):
            raise ValueError(f"{criterion.field} is not an extracted field")
        verdict: Verdict
        status: RowStatus = "needs_review"
        if extracted.value is None:
            verdict, note = "no_evidence", extracted.reason or ""
        elif criterion.field in result.review:
            problem = problems.get(criterion.field, "")
            verdict, note = "no_evidence", f"{criterion.field} is under review: {problem}"
        else:
            met, note = _meets(criterion, extracted.value, today)
            verdict, status = ("pass" if met else "fail"), "accepted"
        checks.append(
            MandatoryCheck(
                criterion=criterion.name,
                field=criterion.field,
                verdict=verdict,
                status=status,
                value="" if extracted.value is None else str(extracted.value),
                citation=extracted.citation,
                note=note,
            )
        )
    return tuple(checks)


def _meets(criterion: Mandatory, value: object, today: date) -> tuple[bool, str]:
    match criterion:
        case OneOf():
            # load_criteria checked every listed value against the field's type.
            allowed = {_as_field_value(value, listed) for listed in criterion.one_of}
            if value in allowed:
                return True, ""
            return False, f"not one of {', '.join(criterion.one_of)}"
        case DaysAhead():
            if not isinstance(value, date):
                raise ValueError(f"{criterion.field} holds no date")
            days = (value - today).days
            if days >= criterion.min_days_ahead:
                return True, ""
            return False, f"{days} days after the run; at least {criterion.min_days_ahead} required"


def _as_field_value(value: object, listed: str) -> object:
    """``listed`` as the type of ``value``, so ``"337127"`` compares to a code."""
    return TypeAdapter[object](type(value)).validate_python(listed)


# --- The judge ---------------------------------------------------------------

JUDGE_INSTRUCTIONS = """\
You judge one document against a buyer's criteria. Its text is given page by \
page, as read from the file. A page read by OCR also comes with its image, \
shown before the text; OCR text may contain recognition errors.

For every criterion, return exactly one of:
- a score, with a citation: the page number, the source and a quote of the \
passage the score rests on.
  - source "text": the quote is copied character for character from that \
page's text. Use it whenever the page's text shows the passage correctly.
  - source "image": the quote is the text exactly as printed on the page image. \
Use it only when the page's text misreads or misses what the image shows.
- null as the value, with citation null and a short reason, when the document \
says nothing the criterion can be judged on.

Scores:
5: the document states the criterion is met in full.
4: the document states most of it is met.
3: the document states part of it is met, or meets it only under a stated condition.
2: the document states little of it is met.
1: the document states something that contradicts the criterion.

Judge only what the document states: never what is likely, what is typical of \
the issuer or what general knowledge suggests. A reason is only for a null \
value. Reply with JSON that matches the schema, and nothing else."""

JUDGE_PACK_NAME = "match"

# The judge's field names come from the criteria file, so its model is built
# at run time. Unpacking a dict into create_model checks each value against
# every keyword parameter, the dunder options included, and no value type
# satisfies them all; through this signature pyright checks the result type
# and Pydantic validates the field definitions when it builds the model.
_build_model: Callable[..., type[StrictModel]] = create_model


def judge_pack(criteria: Criteria) -> Pack[StrictModel]:
    """The judge as a pack: one ``ExtractedField[Score]`` per preference, in file order."""
    if not criteria.preference:
        raise ValueError("no preferences to judge")
    fields: dict[str, tuple[object, object]] = {
        p.name: (ExtractedField[Score], Field(description=p.criterion)) for p in criteria.preference
    }
    schema = _build_model("Judgment", __base__=StrictModel, **fields)
    return Pack(
        name=JUDGE_PACK_NAME,
        schema=schema,
        instructions="Each criterion below is one key of the answer.",
        printed=frozenset(),
    )


def judge(
    document: Document, criteria: Criteria, provider: LLMProvider, *, max_retries: int = 2
) -> ExtractionResult[StrictModel]:
    """Score every preference on ``document``: validated, retried and its quotes checked."""
    return extract(
        document,
        judge_pack(criteria),
        provider,
        max_retries=max_retries,
        engine_instructions=JUDGE_INSTRUCTIONS,
    )


# --- Total and ranking -------------------------------------------------------

_CENT = Decimal("0.01")


def _score(judgment: BaseModel, name: str) -> int | None:
    scored = getattr(judgment, name)
    if not is_field(scored) or not (scored.value is None or isinstance(scored.value, int)):
        raise ValueError(f"{name} is not a score")
    return scored.value


def total[S: BaseModel](judgment: ExtractionResult[S], criteria: Criteria) -> Decimal | None:
    """The weighted mean of the scores on 0-100, to the cent; None when the judgment failed.

    The weighted sum needs every criterion on one scale (the weighted sum
    model); score ``s`` maps to ``(s - 1) / 4``. No evidence maps to 0.
    """
    if judgment.fields is None:
        return None
    weights = sum(p.weight for p in criteria.preference)
    points = Decimal(0)
    for preference in criteria.preference:
        score = _score(judgment.fields, preference.name)
        if score is not None:
            points += preference.weight * Decimal(score - 1) / 4
    return (100 * points / weights).quantize(_CENT, rounding=ROUND_HALF_EVEN)


type Standing = Literal["eligible", "unverified", "excluded", "failed"]
_ORDER: dict[Standing, int] = {"eligible": 0, "unverified": 1, "excluded": 2, "failed": 3}


@dataclass(frozen=True, slots=True)
class Notice:
    """One document of a run: whether it was extracted, its mandatory checks and judgment.

    ``judgment`` is None when the notice was not judged: its extraction
    failed, a mandatory criterion excluded it, or there are no preferences.
    """

    file: str
    extracted: bool
    checks: tuple[MandatoryCheck, ...]
    judgment: ExtractionResult[StrictModel] | None


@dataclass(frozen=True, slots=True)
class Ranked:
    """A notice in the ranking; ``position`` only for notices still in the running."""

    position: int | None
    notice: Notice
    standing: Standing
    total: Decimal | None


def standing_of(notice: Notice) -> Standing:
    if not notice.extracted:
        return "failed"
    verdicts = {check.verdict for check in notice.checks}
    if "fail" in verdicts:
        return "excluded"
    if "no_evidence" in verdicts:
        return "unverified"
    return "eligible"


def rank(notices: Sequence[Notice], criteria: Criteria) -> list[Ranked]:
    """Eligible notices by total, then unverified by total, then excluded, then failed.

    Within a group: highest total first, a failed judgment last, then by file
    name, so the same answers always give the same order.
    """
    scored: list[tuple[Standing, Decimal | None, Notice]] = [
        (
            standing_of(n),
            None if n.judgment is None else total(n.judgment, criteria),
            n,
        )
        for n in notices
    ]
    scored.sort(
        key=lambda item: (
            _ORDER[item[0]],
            item[1] is None,
            -(item[1] or 0),
            item[2].file,
        )
    )
    ranked: list[Ranked] = []
    position = 0
    for standing, notice_total, notice in scored:
        in_running = standing in ("eligible", "unverified")
        position += in_running
        ranked.append(
            Ranked(
                position=position if in_running else None,
                notice=notice,
                standing=standing,
                total=notice_total,
            )
        )
    return ranked


RANKING_COLUMNS: tuple[str, ...] = (
    "rank",
    "file",
    "standing",
    "kind",
    "criterion",
    "verdict",
    "score",
    "weight",
    "value",
    "status",
    "page",
    "source",
    "quote",
    "note",
)


def _cited(citation: Citation | None) -> dict[str, str]:
    if citation is None:
        return {"page": "", "source": "", "quote": ""}
    return {"page": str(citation.page), "source": citation.source, "quote": citation.quote}


def ranking_rows(ranked: Sequence[Ranked], criteria: Criteria) -> Iterator[dict[str, str]]:
    """One row per notice and criterion, then the notice's total row, in ranking order."""
    for entry in ranked:
        notice = entry.notice
        base = {
            "rank": "" if entry.position is None else str(entry.position),
            "file": notice.file,
            "standing": entry.standing,
        }
        for check in notice.checks:
            yield (
                base
                | _cited(check.citation)
                | {
                    "kind": "mandatory",
                    "criterion": check.criterion,
                    "verdict": check.verdict,
                    "value": check.value,
                    "status": check.status,
                    "note": check.note,
                }
            )
        yield from _preference_rows(base, notice.judgment, criteria)
        yield base | _total_row(entry, criteria)


def _preference_rows(
    base: dict[str, str], judgment: ExtractionResult[StrictModel] | None, criteria: Criteria
) -> Iterator[dict[str, str]]:
    if judgment is None or judgment.fields is None:
        return
    problems = dict(error.split(": ", 1) for error in judgment.errors)
    for preference in criteria.preference:
        scored = getattr(judgment.fields, preference.name)
        if not is_field(scored):
            raise ValueError(f"{preference.name} is not a score")
        yield (
            base
            | _cited(scored.citation)
            | {
                "kind": "preference",
                "criterion": preference.name,
                "verdict": "no_evidence" if scored.value is None else "scored",
                "score": "" if scored.value is None else str(scored.value),
                "weight": str(preference.weight),
                "status": "needs_review" if preference.name in judgment.review else "accepted",
                "note": "; ".join(filter(None, (problems.get(preference.name), scored.reason))),
            }
        )


def _total_row(entry: Ranked, criteria: Criteria) -> dict[str, str]:
    notice = entry.notice
    notes: list[str] = []
    status: RowStatus = "accepted"
    match entry.standing:
        case "failed":
            notes.append("extraction failed; see results.csv")
            status = "needs_review"
        case "excluded":
            failed = [c.criterion for c in notice.checks if c.verdict == "fail"]
            notes.append(f"excluded by {', '.join(failed)}; not judged")
        case "unverified":
            open_ = [c.criterion for c in notice.checks if c.verdict == "no_evidence"]
            notes.append(f"no evidence for {', '.join(open_)}; check before relying on it")
            status = "needs_review"
        case "eligible":
            pass
    judgment = notice.judgment
    if judgment is not None and judgment.fields is None:
        notes.append(f"judgment failed: {'; '.join(judgment.errors)}")
        status = "needs_review"
    elif judgment is not None and judgment.fields is not None:
        silent = [p.name for p in criteria.preference if _score(judgment.fields, p.name) is None]
        if silent:
            notes.append(f"no evidence for preference {', '.join(silent)}, counted as score 1")
        if judgment.review:
            # Counted, so the rank shows it; under review, so nobody relies on it unchecked.
            notes.append(f"score of {', '.join(judgment.review)} under review")
            status = "needs_review"
    return {
        "kind": "total",
        "criterion": "",
        "score": "" if entry.total is None else str(entry.total),
        "status": status,
        "note": "; ".join(notes),
    }
