"""Deterministic review checklist for a merged OCR Markdown file.

Helper module called by merge_parts.py; it reports and never edits.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import FOOTNOTE_DEFINITION, PAGE_MARKER_LINE  # noqa: E402

FOOTNOTE_REFERENCE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
PAGE_TAGS = {
    "blank": "[صفحة فارغة فعلياً",
    "missing": "[صفحة مفقودة",
    "illegible": "[نص غير مقروء",
}
NONSTANDARD_CHARACTERS = ("ک", "ی", "ﬁ", "ﬂ")
ISSUE_LABELS = {
    "untagged_empty": "صفحات بلا نص ولا وسم",
    "illegible": "صفحات فيها نص غير مقروء",
    "missing": "صفحات مفقودة في الأصل",
    "blank": "صفحات فارغة فعلياً",
    "undefined_footnote": "حواش مُحال إليها بلا تعريف",
    "unused_footnote": "حواش معرّفة بلا إحالة",
    "unbalanced_quran_brackets": "أقواس قرآنية غير متزنة",
    "nonstandard_characters": "حروف غير قياسية (ک ی ﬁ ﬂ)",
}


def split_pages(markdown_text: str) -> list[tuple[int, str]]:
    """Return (page number, page body) pairs in document order."""
    markers = list(PAGE_MARKER_LINE.finditer(markdown_text))
    pages = []
    for index, marker in enumerate(markers):
        body_end = markers[index + 1].start() if index + 1 < len(markers) else None
        body_start = marker.end()
        pages.append((int(marker.group(1)), markdown_text[body_start:body_end]))
    return pages


def inspect_page(page_body: str) -> list[str]:
    """Return the issue keys found on one page."""
    issues = [key for key, tag in PAGE_TAGS.items() if tag in page_body]
    if not page_body.strip():
        issues.append("untagged_empty")
    references = set(FOOTNOTE_REFERENCE.findall(page_body))
    definitions = set(FOOTNOTE_DEFINITION.findall(page_body))
    if references - definitions:
        issues.append("undefined_footnote")
    if definitions - references:
        issues.append("unused_footnote")
    if page_body.count("﴿") != page_body.count("﴾"):
        issues.append("unbalanced_quran_brackets")
    if any(character in page_body for character in NONSTANDARD_CHARACTERS):
        issues.append("nonstandard_characters")
    return issues


def build_report(markdown_text: str) -> list[str]:
    """Group page numbers by issue and return printable report lines."""
    pages = split_pages(markdown_text)
    if not pages:
        return ["لم يوجد في الملف أي واصم صفحة."]
    pages_by_issue = {key: [] for key in ISSUE_LABELS}
    for page_number, page_body in pages:
        for issue in inspect_page(page_body):
            pages_by_issue[issue].append(page_number)
    lines = [f"عدد الصفحات: {len(pages)}"]
    for key, label in ISSUE_LABELS.items():
        page_numbers = pages_by_issue[key]
        if page_numbers:
            listed = ", ".join(str(number) for number in page_numbers)
            lines.append(f"{label} ({len(page_numbers)}): {listed}")
    if len(lines) == 1:
        lines.append("لا ملاحظات.")
    return lines
