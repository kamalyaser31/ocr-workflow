"""Deterministic review checklist for a merged OCR Markdown file.

Helper module called by merge_parts.py; it reports and never edits.
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import FOOTNOTE_DEFINITION, PAGE_MARKER_LINE  # noqa: E402

FOOTNOTE_REFERENCE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
BOOK_HEADING = re.compile(r"^(#{1,5})[ \t]+(.+?)[ \t]*$")
BOLD_LINE = re.compile(r"^\*\*([^*]+)\*\*:?[ \t]*$")
ARABIC_DIACRITICS = re.compile(r"[\u064b-\u0652\u0640]")
HEADING_NOISE = re.compile(r"(?:\[\^[^\]]+\]|[\W\d_])+")
BOLD_FORM = "سطر عريض"
# Below this, two forms are more likely two different headings.
MIN_HEADING_OCCURRENCES = 3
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
# Issues that can only be settled against the source page.
SOURCE_REVIEW_ISSUES = (
    "untagged_empty",
    "undefined_footnote",
    "unused_footnote",
    "unbalanced_quran_brackets",
)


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
    if any(character in page_body for character in NONSTANDARD_CHARACTERS):
        issues.append("nonstandard_characters")
    return issues


def find_unbalanced_quran_pages(pages: list[tuple[int, str]]) -> list[int]:
    """Return unbalanced pages, allowing one verse to span two pages."""
    unbalanced = []
    open_verse_page = None
    for page_number, page_body in pages:
        balance = page_body.count("﴿") - page_body.count("﴾")
        if open_verse_page is not None:
            closes_open_verse = page_body.find("﴾") != -1 and (
                "﴿" not in page_body or page_body.find("﴾") < page_body.find("﴿")
            )
            if closes_open_verse:
                balance += 1
            else:
                unbalanced.append(open_verse_page)
            open_verse_page = None
        if balance == 1 and page_body.rfind("﴿") > page_body.rfind("﴾"):
            open_verse_page = page_number
        elif balance != 0:
            unbalanced.append(page_number)
    if open_verse_page is not None:
        unbalanced.append(open_verse_page)
    return unbalanced


def heading_key(heading_text: str) -> str:
    """Reduce a heading to its letters, ignoring numbers and diacritics."""
    bare_text = ARABIC_DIACRITICS.sub("", heading_text)
    return HEADING_NOISE.sub(" ", bare_text).strip().casefold()


def find_mixed_headings(pages: list[tuple[int, str]]) -> list[str]:
    """Describe headings that repeat in more than one written form."""
    form_pages = defaultdict(lambda: defaultdict(list))
    printed_text = {}
    for page_number, page_body in pages:
        for line in page_body.splitlines():
            if heading := BOOK_HEADING.match(line):
                form, text = heading.groups()
            elif bold_line := BOLD_LINE.match(line):
                form, text = BOLD_FORM, bold_line.group(1)
            else:
                continue
            if key := heading_key(text):
                form_pages[key][form].append(page_number)
                printed_text.setdefault(key, text.strip("*: "))
    descriptions = []
    for key, forms in form_pages.items():
        occurrences = sum(len(numbers) for numbers in forms.values())
        if len(forms) < 2 or occurrences < MIN_HEADING_OCCURRENCES:
            continue
        ranked = sorted(forms.items(), key=lambda item: -len(item[1]))
        main_form, main_pages = ranked[0]
        details = [f"{main_form} ({len(main_pages)})"]
        for form, numbers in ranked[1:]:
            listed = ", ".join(str(number) for number in numbers)
            details.append(f"{form} ({len(numbers)}): {listed}")
        descriptions.append(f"- {printed_text[key]}: {'؛ '.join(details)}")
    return descriptions


def group_pages_by_issue(pages: list[tuple[int, str]]) -> dict[str, list[int]]:
    """Return the page numbers found for every known issue."""
    pages_by_issue = {key: [] for key in ISSUE_LABELS}
    for page_number, page_body in pages:
        for issue in inspect_page(page_body):
            pages_by_issue[issue].append(page_number)
    pages_by_issue["unbalanced_quran_brackets"] = find_unbalanced_quran_pages(pages)
    return pages_by_issue


def needs_source_review(markdown_text: str) -> bool:
    """Tell whether any reported page must be checked against its source."""
    pages_by_issue = group_pages_by_issue(split_pages(markdown_text))
    return any(pages_by_issue[key] for key in SOURCE_REVIEW_ISSUES)


def build_report(markdown_text: str) -> list[str]:
    """Group page numbers by issue and return printable report lines."""
    pages = split_pages(markdown_text)
    if not pages:
        return ["لم يوجد في الملف أي واصم صفحة."]
    pages_by_issue = group_pages_by_issue(pages)
    lines = [f"عدد الصفحات: {len(pages)}"]
    for key, label in ISSUE_LABELS.items():
        page_numbers = pages_by_issue[key]
        if page_numbers:
            listed = ", ".join(str(number) for number in page_numbers)
            lines.append(f"{label} ({len(page_numbers)}): {listed}")
    mixed_headings = find_mixed_headings(pages)
    if mixed_headings:
        lines.append(f"عناوين كُتبت بأكثر من صورة ({len(mixed_headings)}):")
        lines.extend(mixed_headings)
    if len(lines) == 1:
        lines.append("لا ملاحظات.")
    return lines
