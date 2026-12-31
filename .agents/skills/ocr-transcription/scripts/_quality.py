"""Deterministic review checklist for a merged OCR Markdown file.

Helper module called by merge_parts.py; it reports and never edits.
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import FOOTNOTE_DEFINITION, PAGE_MARKER_LINE  # noqa: E402

# Only at the start of a line does a colon make the mark a definition.
FOOTNOTE_REFERENCE = re.compile(r"(?!^\[\^[^\]\s]+\]:)\[\^([^\]\s]+)\]", re.MULTILINE)
BOOK_HEADING = re.compile(r"^(#{1,5})[ \t]+(.+?)[ \t]*$")
BOLD_LINE = re.compile(r"^\*\*([^*]+)\*\*:?(?:\[\^[^\]\s]+\])?[ \t]*$")
ARABIC_DIACRITICS = re.compile(r"[\u064b-\u0652\u0640]")
HEADING_NOISE = re.compile(r"(?:\[\^[^\]]+\]|[\W\d_])+")
BOLD_FORM = "سطر عريض"
# Below this, two forms are more likely two different headings.
MIN_HEADING_OCCURRENCES = 3
QURAN_BRACKET = re.compile("[﴿﴾]")
PAGE_TAGS = {
    "blank": "[صفحة فارغة فعلياً",
    "missing": "[صفحة مفقودة",
    "illegible": "[نص غير مقروء",
    "withheld": "[صفحة لم تُفرَّغ",
}
NONSTANDARD_CHARACTERS = ("ک", "ی", "ﬁ", "ﬂ")
ISSUE_LABELS = {
    "untagged_empty": "صفحات بلا نص ولا وسم",
    "illegible": "صفحات فيها نص غير مقروء",
    "withheld": "صفحات لم تُفرَّغ وتحتاج إلى إكمال",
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
    # A BOM would hide the first marker from the line-anchored pattern.
    markdown_text = markdown_text.removeprefix("\ufeff")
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


def scan_quran_brackets(page_body: str, depth: int) -> tuple[int, bool, bool]:
    """Return final depth, whether it touched zero, and any stray closing."""
    reached_zero = has_stray_closing = False
    for bracket in QURAN_BRACKET.findall(page_body):
        if bracket == "﴿":
            depth += 1
        elif depth == 0:
            has_stray_closing = True
        else:
            depth -= 1
            reached_zero = reached_zero or depth == 0
    return depth, reached_zero, has_stray_closing


def find_unbalanced_quran_pages(pages: list[tuple[int, str]]) -> list[int]:
    """Return unbalanced pages, allowing one verse to span two pages."""
    unbalanced = set()
    open_verse_page = None
    for page_number, page_body in pages:
        depth, closes_open_verse, has_stray_closing = scan_quran_brackets(page_body, 1)
        follows_open_verse = (
            open_verse_page is not None and page_number == open_verse_page + 1
        )
        if not (follows_open_verse and closes_open_verse):
            if open_verse_page is not None:
                unbalanced.add(open_verse_page)
            # Rescan alone, so one unclosed verse is not blamed on later pages.
            depth, _, has_stray_closing = scan_quran_brackets(page_body, 0)
        if has_stray_closing or depth > 1:
            unbalanced.add(page_number)
        open_verse_page = page_number if depth == 1 else None
    if open_verse_page is not None:
        unbalanced.add(open_verse_page)
    return sorted(unbalanced)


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
