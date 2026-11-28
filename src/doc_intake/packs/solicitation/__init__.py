"""Solicitation pack: what a bidder reads first in a US federal contract notice (#70).

The fields follow the SAM.gov notice record (Get Opportunities Public API):
number, notice type, agency, NAICS code, set-aside, response deadline and
place of performance, plus the requirement's title. Each one is read from the
attached document, never from SAM.gov's metadata: a field the document does
not state is null, even when the notice record has it (invariant 1).

Left out until a client needs them: line items and product lists (a table
reader, #73), the SAM.gov notice id (a system id that documents do not print)
and the place of performance below the state.
"""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from doc_intake.core.extract import Pack
from doc_intake.core.result import ExtractedField, IsoDate, StrictModel

type NoticeType = Literal[
    "solicitation", "presolicitation", "sources_sought", "amendment", "justification"
]
# The "Set-Aside Values" table of the Get Opportunities Public API
# (https://open.gsa.gov/api/get-opportunities-public-api/), plus NONE for a
# notice that states it is not set aside (unrestricted, full and open).
type SetAside = Literal[
    "SBA",
    "SBP",
    "8A",
    "8AN",
    "HZC",
    "HZS",
    "SDVOSBC",
    "SDVOSBS",
    "WOSB",
    "WOSBSS",
    "EDWOSB",
    "EDWOSBSS",
    "LAS",
    "IEE",
    "ISBEE",
    "BICiv",
    "VSA",
    "VSS",
    "NONE",
]
type NaicsCode = Annotated[str, StringConstraints(pattern=r"^\d{6}$")]
type StateCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]


class Solicitation(StrictModel, frozen=True):
    """Fields of one contract notice document. Every field is either a value
    cited from the document or null with the reason it is missing; never a guess."""

    solicitation_number: ExtractedField[str] = Field(
        description="Solicitation or notice number as printed, without label."
    )
    notice_type: ExtractedField[NoticeType] = Field(
        description="What the document says it is; null when it does not say."
    )
    agency: ExtractedField[str] = Field(
        description="Highest organization printed in full as the notice's issuer."
    )
    naics_code: ExtractedField[NaicsCode] = Field(description="Six-digit NAICS code.")
    set_aside: ExtractedField[SetAside] = Field(
        description="SAM.gov set-aside code stated in the text; null when not stated."
    )
    response_due_date: ExtractedField[IsoDate] = Field(
        description="Date responses are due, as YYYY-MM-DD; the quote keeps it as printed."
    )
    place_of_performance_state: ExtractedField[StateCode] = Field(
        description="Two-letter USPS code of the US state of delivery or performance."
    )
    title: ExtractedField[str] = Field(description="Title of the requirement as printed.")


SOLICITATION = Pack(
    name="solicitation",
    schema=Solicitation,
    printed=frozenset({"solicitation_number", "agency", "title"}),
    instructions="""\
The document is one attachment of a US federal contract notice posted on SAM.gov.
- solicitation_number: the solicitation, RFQ, RFP or notice number of this \
procurement as printed, without its label; not a requisition, purchase request, \
contract, order or amendment number. For an amendment, the number of the \
solicitation it amends, without the amendment suffix.
- notice_type: what the document says it is, in a heading or a sentence about \
itself ("This is a combined synopsis/solicitation", "SOURCES SOUGHT"); the \
printed title or box labels of a standard form ("SOLICITATION/CONTRACT/ORDER \
FOR COMMERCIAL ...", "RFQ IFB RFP") and the boilerplate of a clause ("this \
solicitation or contract") do not say it. "solicitation" for a request for \
quotations or proposals, an invitation for bids or a combined \
synopsis/solicitation; "presolicitation" for a presolicitation notice or a \
synopsis of a proposed contract action; "sources_sought" for a sources sought \
notice, a request for information or a market survey; "amendment" for an \
amendment of a solicitation; "justification" for a justification or \
determination for other than full and open competition (limited sources, brand \
name). Null when the document does not say, as in a statement of work or a \
specification alone.
- agency: the highest organization the document prints in full where it says \
who issues the notice (letterhead, "issued by", "The ... is seeking"), as \
printed ("Department of the Navy", "Defense Commissary Agency", "Bureau of \
Indian Affairs"); not an organization named only in a clause, a definition or \
a regulation reference. Null when the issuer is printed only as an abbreviation.
- naics_code: the six-digit NAICS code stated for this acquisition; not a code \
quoted in a clause's general text, nor an alternative code. Null when the \
document states more than one code for the same acquisition.
- set_aside: the set-aside the text states for this acquisition, as its SAM.gov \
code: SBA (total small business), SBP (partial small business), 8A, 8AN (8(a) \
sole source), HZC, HZS (HUBZone set-aside, sole source), SDVOSBC, SDVOSBS \
(service-disabled veteran-owned set-aside, sole source), WOSB, WOSBSS, EDWOSB, \
EDWOSBSS (women-owned, economically disadvantaged women-owned; set-aside, sole \
source), LAS (local area), IEE, ISBEE (Indian economic enterprise, Indian small \
business economic enterprise), BICiv (Buy Indian), VSA, VSS (veteran-owned \
set-aside, sole source); NONE when the text states the acquisition is \
unrestricted or full and open. When the text states ISBEE together with IEE \
(jointly or as the fallback), ISBEE. The headings and box labels of a standard form (SF 1449: \
"WOMEN-OWNED SMALL BUSINESS", "8(A)", "UNRESTRICTED OR SET ASIDE") are printed \
whether or not their box is checked, so they state nothing: null unless a \
sentence or a filled-in value states the set-aside, or the text itself shows \
which box is checked: a mark before one label (an "X", or stray characters \
such as "[8j" where a checked box was extracted) while the others show an \
empty "□".
- response_due_date: the date offers, quotations, proposals or responses are \
due, converted to YYYY-MM-DD; the quote keeps the date as printed. For an \
amendment, the new due date when it states one. Not a date for questions, site \
visits, delivery or payment. Null when no due date is printed.
- place_of_performance_state: the two-letter USPS code of the US state, \
district or territory where the supplies are finally delivered (the ultimate \
consignee, not a consolidation or transit point) or the work is performed, \
also when the state is printed by name; null when the document names more \
than one state, a location outside the US, or none. Not the address of the \
contracting office.
- title: the title of the requirement as printed, after a label such as \
"Project Title", "Title" or "Subject" or as the notice heading, without the \
notice type, number or label ("Classroom Furniture Replacement"); null when \
no title is printed.""",
)
