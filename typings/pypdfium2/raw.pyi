# Minimal stub: only the raw PDFium API doc_intake/core/ingest.py uses to read
# form fields (pypdfium2 5.15 has no helper for it). Signatures copied from the
# installed pypdfium2_raw/bindings.py (argtypes and restype); constants from the
# same file. Helper objects (PdfPage, PdfFormEnv) "automatically resolve to the
# raw object handle" when passed (pypdfium2 README, Raw PDFium API), so the
# parameters take them. The ingest form tests exercise each function.

from ctypes import Array, c_ushort

from pypdfium2 import PdfFormEnv, PdfPage

FPDF_WCHAR = c_ushort

FPDF_ANNOT_WIDGET: int
FPDF_ANNOT_FLAG_HIDDEN: int
FPDF_ANNOT_FLAG_NOVIEW: int
FPDF_FORMFIELD_CHECKBOX: int
FPDF_FORMFIELD_RADIOBUTTON: int
FPDF_FORMFIELD_COMBOBOX: int
FPDF_FORMFIELD_LISTBOX: int
FPDF_FORMFIELD_TEXTFIELD: int

class FPDF_ANNOTATION:
    """An annotation handle; a NULL pointer (failure) is falsy."""

    def __bool__(self) -> bool: ...

# ctypes passes an array where a parameter is a pointer to its element type.
type WcharBuffer = Array[c_ushort]

def FPDFPage_GetAnnotCount(page: PdfPage, /) -> int: ...
def FPDFPage_GetAnnot(page: PdfPage, index: int, /) -> FPDF_ANNOTATION: ...
def FPDFPage_CloseAnnot(annot: FPDF_ANNOTATION, /) -> None: ...
def FPDFAnnot_GetSubtype(annot: FPDF_ANNOTATION, /) -> int: ...
def FPDFAnnot_GetFlags(annot: FPDF_ANNOTATION, /) -> int: ...
def FPDFAnnot_GetFormFieldType(form: PdfFormEnv, annot: FPDF_ANNOTATION, /) -> int: ...
def FPDFAnnot_IsChecked(form: PdfFormEnv, annot: FPDF_ANNOTATION, /) -> int: ...
def FPDFAnnot_GetFormFieldName(
    form: PdfFormEnv, annot: FPDF_ANNOTATION, buffer: WcharBuffer | None, buflen: int, /
) -> int: ...
def FPDFAnnot_GetFormFieldAlternateName(
    form: PdfFormEnv, annot: FPDF_ANNOTATION, buffer: WcharBuffer | None, buflen: int, /
) -> int: ...
def FPDFAnnot_GetFormFieldValue(
    form: PdfFormEnv, annot: FPDF_ANNOTATION, buffer: WcharBuffer | None, buflen: int, /
) -> int: ...
