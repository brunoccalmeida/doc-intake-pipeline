"""Ingest turns a file into text per page, from the PDF text layer or from OCR.

Every fixture is generated here (no client data, nothing downloaded): a PDF
with a text layer is written by hand, and images are drawn with Pillow, so a
scanned page is an image whose words only OCR can recover.
"""

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
from PIL import Image, ImageDraw, ImageFont
from pydantic import ValidationError

from doc_intake.core.config import Settings
from doc_intake.core.ingest import (
    EmptyDocumentError,
    OcrDataMissingError,
    PageImage,
    PageText,
    UnreadableDocumentError,
    UnsupportedFileTypeError,
    ingest,
    pixel_digest,
)

PNG_PAGE = PageImage(media_type="image/png", data=b"\x89PNG\r\n\x1a\n")


@pytest.fixture(scope="module")
def tessdata_dir() -> Path:
    """The OCR language data; missing data is a failure, never a skip."""
    path = Settings().tessdata_dir
    if not (path / "eng.traineddata").is_file():
        pytest.fail(f"no eng.traineddata in {path}: run 'uv run poe fetch-tessdata'")
    return path


def write_pdf(path: Path, pages: list[str | Image.Image]) -> Path:
    """Write a minimal PDF, one page per item.

    A ``str`` page is a real text layer; each ``\\n`` starts a new line (``T*``
    with 40 pt leading). An image page has no text at all, like a scan: the
    image is embedded raw (8-bit grayscale) across the top of the page.
    """
    path.write_bytes(serialize_pdf(pdf_objects(pages)))
    return path


def pdf_objects(pages: list[str | Image.Image]) -> list[bytes]:
    """The objects of ``write_pdf``'s file, object 1 first."""
    count = len(pages)
    # Objects 1-3 are shared; page i owns 4+3i (page), 5+3i (content), 6+3i (image or null).
    kids = " ".join(f"{4 + 3 * i} 0 R" for i in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, page in enumerate(pages):
        content_ref, image_ref = 5 + 3 * i, 6 + 3 * i
        if isinstance(page, str):
            lines = " T* ".join(f"({line}) Tj" for line in page.split("\n"))
            content = f"BT /F1 24 Tf 40 TL 72 720 Td {lines} ET".encode()
            image = b"null"
        else:
            gray = page.convert("L")
            height = 612 * gray.height / gray.width
            content = f"q 612 0 0 {height:.2f} 0 {792 - height:.2f} cm /Im0 Do Q".encode()
            pixels = gray.tobytes()
            image = b"<< /Type /XObject /Subtype /Image /Width %d /Height %d" % gray.size + (
                b" /ColorSpace /DeviceGray /BitsPerComponent 8 /Length %d >>\nstream\n%s\nendstream"
                % (len(pixels), pixels)
            )
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources <<"
            b" /Font << /F1 3 0 R >> /XObject << /Im0 %d 0 R >> >> /Contents %d 0 R >>"
            % (image_ref, content_ref)
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        objects.append(image)
    return objects


def serialize_pdf(objects: list[bytes]) -> bytes:
    """A PDF file of ``objects``, numbered from 1 in order, object 1 the catalog."""
    out = bytearray(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref_at,
    )
    return bytes(out)


@dataclass(frozen=True)
class FormField:
    """One AcroForm field, with one widget per option for a radio group.

    ``value`` is what was filled in: a text or combo box value, a checkbox's
    on state (``"Yes"``; empty is unchecked) or a radio group's chosen option
    (empty is none). ``options`` are a combo or list box's choices or a radio
    group's buttons. ``tooltip`` is the field's alternate name (``/TU``);
    ``flags`` is the widget's annotation flags (``/F``; 2 Hidden, 32 NoView).
    """

    name: str
    value: str = ""
    tooltip: str | None = None
    kind: Literal["text", "checkbox", "combo", "list", "radio"] = "text"
    options: tuple[str, ...] = ()
    flags: int = 0


def pdf_text(text: str) -> bytes:
    """A PDF hex string (UTF-16BE with BOM): any character, no escaping.

    ``surrogatepass`` lets a test write a malformed string (a lone surrogate).
    """
    return b"<FEFF%s>" % text.encode("utf-16-be", "surrogatepass").hex().upper().encode()


def write_form_pdf(path: Path, page: str | Image.Image, fields: list[FormField]) -> Path:
    """Write a one-page fillable PDF (AcroForm): ``page`` as in ``write_pdf``, plus ``fields``.

    Every widget is an annotation on the page. Checkboxes and radio buttons
    have an empty appearance for each state, so PDFium can tell which is on.
    """
    # write_pdf's objects 1-6 with the catalog (1) and the page (4) rewritten;
    # 7 is the shared empty appearance, then each field and its widgets.
    objects = [*pdf_objects([page]), b"<< /Length 0 >>\nstream\n\nendstream"]
    field_refs: list[int] = []
    widget_refs: list[int] = []

    def widget_rect() -> bytes:
        top = 520 - 30 * len(widget_refs)
        return b"/Rect [72 %d 300 %d]" % (top - 20, top)

    for field in fields:
        number = len(objects) + 1
        field_refs.append(number)
        own = b"/T %s" % pdf_text(field.name)
        if field.tooltip is not None:
            own += b" /TU %s" % pdf_text(field.tooltip)
        widget = b"/Type /Annot /Subtype /Widget /P 4 0 R"
        if field.flags:
            widget += b" /F %d" % field.flags
        match field.kind:
            case "text":
                body = b"/FT /Tx /V %s" % pdf_text(field.value)
            case "combo" | "list":
                choices = b" ".join(pdf_text(option) for option in field.options)
                # Ff bit 18: combo box; a choice field without it is a list box
                # (ISO 32000-1, table 230).
                flags = b" /Ff 131072" if field.kind == "combo" else b""
                body = b"/FT /Ch%s /Opt [%s] /V %s" % (flags, choices, pdf_text(field.value))
            case "checkbox":
                state = b"/Yes" if field.value else b"/Off"
                body = b"/FT /Btn /V %s /AS %s /AP << /N << /Yes 7 0 R /Off 7 0 R >> >>" % (
                    state,
                    state,
                )
            case "radio":
                kids = range(number + 1, number + 1 + len(field.options))
                chosen = f"/{field.value}".encode() if field.value else b"/Off"
                # Ff bits 15 and 16: no toggle to off, radio (ISO 32000-1, table 226).
                objects.append(
                    b"<< /FT /Btn /Ff 49152 %s /V %s /Kids [%s] >>"
                    % (own, chosen, " ".join(f"{kid} 0 R" for kid in kids).encode())
                )
                for option in field.options:
                    widget_refs.append(len(objects) + 1)
                    on = f"/{option}".encode()
                    state = on if option == field.value else b"/Off"
                    objects.append(
                        b"<< %s %s /Parent %d 0 R /AS %s /AP << /N << %s 7 0 R /Off 7 0 R >> >> >>"
                        % (widget, widget_rect(), number, state, on)
                    )
                continue
        widget_refs.append(number)
        objects.append(b"<< %s %s %s %s >>" % (widget, widget_rect(), own, body))

    fields_array = " ".join(f"{ref} 0 R" for ref in field_refs).encode()
    annots = " ".join(f"{ref} 0 R" for ref in widget_refs).encode()
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [%s] >> >>" % fields_array
    objects[3] = objects[3].replace(b" /Contents", b" /Annots [%s] /Contents" % annots)
    path.write_bytes(serialize_pdf(objects))
    return path


def draw_text(text: str) -> Image.Image:
    """A white page with black printed text: what a scanner produces, minus the noise."""
    image = Image.new("L", (1400, 240), color=255)
    ImageDraw.Draw(image).text((40, 70), text, fill=0, font=ImageFont.load_default(size=64))
    return image


def faded_receipt_with_scanner_borders() -> Image.Image:
    """Light-grey print on white between two black bands, like SROIE X51006619346.

    A thermal roll fades to grey; the scanner lid leaves black bands above and
    below the paper. Those few dark rows were enough for Tesseract's global
    Otsu threshold to land between black and white, erasing the grey print.
    """
    image = Image.new("L", (1400, 400), color=255)
    draw = ImageDraw.Draw(image)
    draw.text((40, 150), "TOTAL 12.50 CASH", fill=200, font=ImageFont.load_default(size=64))
    draw.rectangle((0, 0, 1399, 11), fill=0)
    draw.rectangle((0, 388, 1399, 399), fill=0)
    return image


def words(page: PageText) -> set[str]:
    return set(page.text.split())


def test_pdf_with_text_layer_is_read_without_ocr(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "receipt.pdf", ["TOTAL 12.50", "THANK YOU"])

    # No language data: reaching OCR would raise OcrDataMissingError.
    document = ingest(pdf, tessdata_dir=tmp_path / "no-tessdata")

    assert [page.number for page in document.pages] == [1, 2]
    assert [page.source for page in document.pages] == ["text_layer", "text_layer"]
    assert {"TOTAL", "12.50"} <= words(document.pages[0])
    assert {"THANK", "YOU"} <= words(document.pages[1])


def test_line_breaks_are_newlines_and_text_is_otherwise_literal(tmp_path: Path) -> None:
    # PDFium ends lines with "\r\n" (observed with pypdfium2 5.15); a citation
    # quotes this text, so one line-break convention, nothing else changed.
    pdf = write_pdf(tmp_path / "receipt.pdf", ["TOTAL 12.50\nTHANK YOU"])

    document = ingest(pdf, tessdata_dir=tmp_path)

    assert document.pages[0].text == "TOTAL 12.50\nTHANK YOU"


def test_filled_form_fields_follow_the_page_text_under_their_labels(tmp_path: Path) -> None:
    # A fillable form keeps what was typed as field values, outside the text
    # layer (issue #96). The label is the field's tooltip, else its name.
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [
            FormField("Page1.SOLNUM", "FN1625-26", tooltip="5. SOLICITATION NUMBER"),
            FormField("10naics", "337215"),
        ],
    )

    page = ingest(pdf, tessdata_dir=tmp_path / "no-tessdata").pages[0]

    assert page.source == "text_layer"
    assert page.text == (
        "SOLICITATION\n\nForm fields:\n5. SOLICITATION NUMBER: FN1625-26\n10naics: 337215"
    )


def test_empty_form_fields_add_nothing(tmp_path: Path) -> None:
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [FormField("blank"), FormField("spaces", "   ", tooltip="8. OFFER DUE DATE")],
    )

    assert ingest(pdf, tessdata_dir=tmp_path).pages[0].text == "SOLICITATION"


def test_a_checked_box_is_read_and_an_unchecked_one_is_not(tmp_path: Path) -> None:
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [
            FormField("14rfqcheckbox", "Yes", kind="checkbox"),
            FormField("14ifbcheckbox", kind="checkbox"),
        ],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\n14rfqcheckbox: Yes"


def test_a_radio_group_gives_its_chosen_button_once(tmp_path: Path) -> None:
    # Each button is a widget of the same field; only the one that is on
    # stands for the field, so the choice is listed once.
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [
            FormField("method", "RFQ", tooltip="14. METHOD", kind="radio", options=("IFB", "RFQ")),
            FormField("unset", kind="radio", options=("A", "B")),
        ],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\n14. METHOD: RFQ"


def test_a_combo_box_gives_its_chosen_option(tmp_path: Path) -> None:
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [FormField("state", "WA", tooltip="State", kind="combo", options=("OR", "WA"))],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\nState: WA"


def test_a_list_box_gives_its_chosen_option(tmp_path: Path) -> None:
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [FormField("unit", "EA", tooltip="Unit", kind="list", options=("BX", "EA"))],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\nUnit: EA"


@pytest.mark.parametrize("flag", [2, 32], ids=["hidden", "noview"])
def test_a_field_not_shown_is_not_read(tmp_path: Path, flag: int) -> None:
    # A Hidden widget is neither displayed nor printed, a NoView one is not
    # displayed (ISO 32000-1, table 165): no reader of the page sees its value,
    # so the document does not show it (AGENTS.md invariant 1).
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [FormField("shown", "A-17"), FormField("internal", "B-99", flags=flag)],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\nshown: A-17"


def test_a_malformed_form_value_drops_the_bad_character_like_the_text_layer(
    tmp_path: Path,
) -> None:
    # A lone UTF-16 surrogate is a malformed PDF string; strict decoding would
    # raise UnicodeDecodeError, which is not an IngestError, and stop a whole
    # folder run. The text layer drops such characters (pypdfium2's
    # get_text_bounded, errors="ignore"); form values do the same.
    pdf = write_form_pdf(tmp_path / "form.pdf", "SOLICITATION", [FormField("n", "A\ud800-17")])

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\nn: A-17"


def test_form_value_line_breaks_are_newlines(tmp_path: Path) -> None:
    # Text field values break lines with "\r" (seen in SAM.gov SF 1449 forms);
    # a citation quotes one convention, the same as the text layer's.
    pdf = write_form_pdf(
        tmp_path / "form.pdf",
        "SOLICITATION",
        [FormField("address", "PO BOX 11849\rLEXINGTON, KY\r\n40578", tooltip="18a. PAY BY")],
    )

    text = ingest(pdf, tessdata_dir=tmp_path).pages[0].text

    assert text == "SOLICITATION\n\nForm fields:\n18a. PAY BY: PO BOX 11849\nLEXINGTON, KY\n40578"


def test_form_fields_on_a_scanned_page_join_its_ocr_text_and_leave_its_image_alone(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    # The value reaches the model once, as text: the page image is rendered
    # without the form layer, the same image as the page without a form.
    scan = draw_text("TOTAL 12.50 CASH")
    form = write_form_pdf(tmp_path / "form.pdf", scan, [FormField("invoice", "A-17")])
    plain = write_pdf(tmp_path / "plain.pdf", [scan])

    page = ingest(form, tessdata_dir=tessdata_dir).pages[0]
    plain_page = ingest(plain, tessdata_dir=tessdata_dir).pages[0]

    assert page.source == "ocr"
    assert page.text == plain_page.text + "\n\nForm fields:\ninvoice: A-17"
    assert page.image is not None
    assert plain_page.image is not None
    assert page.image.digest == plain_page.image.digest


def test_faded_print_between_dark_scanner_borders_is_read(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    image = tmp_path / "receipt.png"
    faded_receipt_with_scanner_borders().save(image)

    document = ingest(image, tessdata_dir=tessdata_dir)

    assert {"TOTAL", "12.50", "CASH"} <= words(document.pages[0])


def test_dark_borders_are_whitened_keeping_the_page_size(
    tmp_path: Path, tessdata_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cropping them instead left print touching the image edge, and Tesseract
    # then dropped the amount column of SROIE X51007339159 (issue #19); tessdoc
    # "Missing borders" warns about such tight crops.
    seen: list[Image.Image] = []

    def fake_image_to_text(image: Image.Image, **_: str) -> str:
        seen.append(image)
        return "TOTAL"

    monkeypatch.setattr("doc_intake.core.ingest.tesserocr.image_to_text", fake_image_to_text)
    page = faded_receipt_with_scanner_borders()
    path = tmp_path / "receipt.png"
    page.save(path)

    ingest(path, tessdata_dir=tessdata_dir)

    ocr_input = seen[0].convert("L")
    assert ocr_input.size == page.size
    width, height = page.size
    white = (255, 255)  # (darkest, brightest) of a pure white region
    assert ocr_input.crop((0, 0, width, 12)).getextrema() == white, "top border still dark"
    assert ocr_input.crop((0, height - 12, width, height)).getextrema() == white, (
        "bottom border still dark"
    )


def test_palette_image_with_dark_borders_keeps_its_colours(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    # Optimized PNGs are often palette ("P") images: whitening the border must
    # not drop the palette and turn the print into other colours.
    image = tmp_path / "receipt.png"
    faded_receipt_with_scanner_borders().convert("P").save(image)

    document = ingest(image, tessdata_dir=tessdata_dir)

    assert {"TOTAL", "12.50", "CASH"} <= words(document.pages[0])


def test_page_without_dark_borders_reaches_ocr_unchanged(
    tmp_path: Path, tessdata_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A recording is keyed by the document text (evals/recording.py), so the
    # border trim must leave a borderless page exactly as it was.
    page = draw_text("TOTAL 12.50 CASH")
    seen: list[Image.Image] = []

    def fake_image_to_text(image: Image.Image, **_: str) -> str:
        seen.append(image)
        return "TOTAL"

    monkeypatch.setattr("doc_intake.core.ingest.tesserocr.image_to_text", fake_image_to_text)
    path = tmp_path / "receipt.png"
    page.save(path)

    ingest(path, tessdata_dir=tessdata_dir)

    assert seen[0].size == page.size
    assert seen[0].tobytes() == page.tobytes(), "same size, different pixels"


def test_all_dark_image_is_empty_not_a_crash(tmp_path: Path, tessdata_dir: Path) -> None:
    # Every row is "dark border": trimming must not leave a zero-size image.
    image = tmp_path / "receipt.png"
    Image.new("L", (300, 200), color=0).save(image)

    with pytest.raises(EmptyDocumentError):
        ingest(image, tessdata_dir=tessdata_dir)


@pytest.mark.parametrize("name", ["receipt.png", "receipt.jpg", "RECEIPT.JPEG"])
def test_image_is_read_with_ocr(tmp_path: Path, tessdata_dir: Path, name: str) -> None:
    image = tmp_path / name
    draw_text("TOTAL 12.50 CASH").save(image)

    document = ingest(image, tessdata_dir=tessdata_dir)

    assert len(document.pages) == 1
    page = document.pages[0]
    assert (page.number, page.source) == (1, "ocr")
    assert {"TOTAL", "12.50", "CASH"} <= words(page)


@pytest.mark.parametrize(
    ("name", "media_type"),
    [("receipt.png", "image/png"), ("receipt.jpg", "image/jpeg"), ("RECEIPT.JPEG", "image/jpeg")],
)
def test_image_page_keeps_the_original_file_for_the_model(
    tmp_path: Path, tessdata_dir: Path, name: str, media_type: str
) -> None:
    # The file's own bytes, not a re-encoding: every lossy pass blurs print
    # (Anthropic docs, "Vision", image quality guidance).
    image = tmp_path / name
    draw_text("TOTAL 12.50 CASH").save(image)

    page = ingest(image, tessdata_dir=tessdata_dir).pages[0]

    assert page.image is not None
    assert page.image.media_type == media_type
    assert page.image.data == image.read_bytes()


def test_image_whose_content_is_not_its_extension_is_unreadable(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    # The media type sent to the model comes from the content; a GIF named
    # .png would be declared as PNG and rejected by the API, so it fails here.
    image = tmp_path / "receipt.png"
    draw_text("TOTAL 12.50 CASH").save(image, format="GIF")

    with pytest.raises(UnreadableDocumentError, match=r"receipt\.png.*GIF"):
        ingest(image, tessdata_dir=tessdata_dir)


def test_scanned_pdf_without_text_layer_is_read_with_ocr(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    scanned = tmp_path / "scanned.pdf"
    draw_text("TOTAL 12.50 CASH").save(scanned, resolution=150.0)

    document = ingest(scanned, tessdata_dir=tessdata_dir)

    assert [page.source for page in document.pages] == ["ocr"]
    assert {"TOTAL", "12.50", "CASH"} <= words(document.pages[0])


def test_scanned_pdf_page_sends_the_rendered_page_the_ocr_read(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    scanned = tmp_path / "scanned.pdf"
    draw_text("TOTAL 12.50 CASH").save(scanned, resolution=150.0)  # 1400x240 px at 150 dpi

    page = ingest(scanned, tessdata_dir=tessdata_dir).pages[0]

    assert page.image is not None
    assert page.image.media_type == "image/png"  # lossless: no compression artefacts
    with Image.open(io.BytesIO(page.image.data)) as rendered:
        assert rendered.format == "PNG"
        assert rendered.size == (2800, 480)  # the same 300 dpi render OCR read


def test_text_layer_page_carries_no_image(tmp_path: Path) -> None:
    # Its text is exact, so an image would only add tokens (issue #26).
    pdf = write_pdf(tmp_path / "receipt.pdf", ["TOTAL 12.50"])

    page = ingest(pdf, tessdata_dir=tmp_path / "no-tessdata").pages[0]

    assert page.image is None


def test_ocr_page_requires_its_image() -> None:
    with pytest.raises(ValidationError, match="an OCR page carries the image it was read from"):
        PageText(number=1, text="TOTAL", source="ocr", image=None)


def test_text_layer_page_rejects_an_image() -> None:
    with pytest.raises(ValidationError, match="a text layer page carries no image"):
        PageText(number=1, text="TOTAL", source="text_layer", image=PNG_PAGE)


def test_ocr_without_language_data_names_the_fix(tmp_path: Path) -> None:
    image = tmp_path / "receipt.png"
    draw_text("TOTAL").save(image)

    with pytest.raises(OcrDataMissingError, match=r"DOC_INTAKE_TESSDATA_DIR.*fetch-tessdata"):
        ingest(image, tessdata_dir=tmp_path / "no-tessdata")


@pytest.mark.parametrize("name", ["receipt.docx", "receipt.txt", "receipt"])
def test_unsupported_extension_raises_a_named_error(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"anything")

    with pytest.raises(UnsupportedFileTypeError, match=name):
        ingest(path, tessdata_dir=tmp_path)


@pytest.mark.parametrize("name", ["broken.pdf", "broken.png"])
def test_corrupt_file_is_unreadable(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"not really a document")

    with pytest.raises(UnreadableDocumentError, match=name):
        ingest(path, tessdata_dir=tmp_path)


def test_missing_file_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(UnreadableDocumentError, match=r"missing\.pdf"):
        ingest(tmp_path / "missing.pdf", tessdata_dir=tmp_path)


def test_document_without_any_text_is_an_error(tmp_path: Path, tessdata_dir: Path) -> None:
    blank = tmp_path / "blank.png"
    Image.new("L", (600, 300), color=255).save(blank)

    with pytest.raises(EmptyDocumentError, match=r"blank\.png"):
        ingest(blank, tessdata_dir=tessdata_dir)


def test_document_is_immutable(tmp_path: Path) -> None:
    # pyright already rejects these assignments statically; this test covers the
    # runtime layer, for code paths a type checker does not see (e.g. setattr).
    document = ingest(write_pdf(tmp_path / "r.pdf", ["TOTAL"]), tessdata_dir=tmp_path)
    page = document.pages[0]

    with pytest.raises(ValidationError, match="frozen"):
        document.pages = ()  # pyright: ignore[reportAttributeAccessIssue]  # deliberate
    with pytest.raises(ValidationError, match="frozen"):
        page.text = "OTHER"  # pyright: ignore[reportAttributeAccessIssue]  # deliberate


def test_mixed_pdf_chooses_text_layer_or_ocr_per_page(tmp_path: Path, tessdata_dir: Path) -> None:
    pdf = write_pdf(tmp_path / "mixed.pdf", ["THANK YOU", draw_text("TOTAL 12.50 CASH")])

    document = ingest(pdf, tessdata_dir=tessdata_dir)

    assert [page.source for page in document.pages] == ["text_layer", "ocr"]
    assert {"THANK", "YOU"} <= words(document.pages[0])
    assert {"TOTAL", "12.50", "CASH"} <= words(document.pages[1])


def test_pdf_with_a_broken_page_is_unreadable(tmp_path: Path) -> None:
    # The file opens (header and xref are fine) but its only page points to an
    # object that does not exist: PDFium fails at the page, not at the open.
    pdf = write_pdf(tmp_path / "broken-page.pdf", ["TOTAL"])
    pdf.write_bytes(pdf.read_bytes().replace(b"/Kids [4 0 R]", b"/Kids [9 0 R]"))

    with pytest.raises(UnreadableDocumentError, match=r"broken-page\.pdf"):
        ingest(pdf, tessdata_dir=tmp_path)


def test_oversized_image_is_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pillow refuses images over 2x MAX_IMAGE_PIXELS (decompression bomb), and
    # that error is not an OSError. Lowering the limit keeps the fixture small.
    image = tmp_path / "huge.png"
    Image.new("L", (100, 100), color=255).save(image)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)

    with pytest.raises(UnreadableDocumentError, match=r"huge\.png"):
        ingest(image, tessdata_dir=tmp_path)


def test_a_rendered_page_is_identified_by_its_pixels_not_its_png_bytes(
    tmp_path: Path, tessdata_dir: Path
) -> None:
    # PNG compression differs by platform (Pillow bundles zlib-ng on Windows,
    # zlib on Linux: same pixels, other bytes), and the eval's recording key
    # hashes each image: a key that followed the bytes would not replay in CI (#70).
    scanned = tmp_path / "scanned.pdf"
    draw_text("TOTAL 12.50 CASH").save(scanned, resolution=150.0)

    page = ingest(scanned, tessdata_dir=tessdata_dir).pages[0]

    assert page.image is not None
    with Image.open(io.BytesIO(page.image.data)) as rendered:
        recompressed = io.BytesIO()
        rendered.save(recompressed, format="PNG", compress_level=1)
    with Image.open(recompressed) as other:
        assert page.image.digest == pixel_digest(other)
    assert recompressed.getvalue() != page.image.data


def test_a_file_image_is_identified_by_its_own_bytes(tmp_path: Path, tessdata_dir: Path) -> None:
    # The file is sent as it is, so its bytes are stable: the digest every
    # recorded receipt and invoice key was built on.
    image = tmp_path / "receipt.jpg"
    draw_text("TOTAL 12.50 CASH").save(image)

    page = ingest(image, tessdata_dir=tessdata_dir).pages[0]

    assert page.image is not None
    assert page.image.digest == hashlib.sha256(image.read_bytes()).hexdigest()
