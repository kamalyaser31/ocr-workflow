"""Find the quoted verses of a transcription: the text between ﴿ and ﴾.

Helper module without a command line, used by verify_quran.py and
convert_to_docx.py.
"""

import re
import sys
from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import PAGE_MARKER_LINE  # noqa: E402

HIDDEN = "\x01"
PAGE_NOTES = re.compile(
    r"^--- Footnotes ---[ \t]*$.*?(?=\n--- Page |\Z)|^\[\^[^\]\s]+\]:[^\n]*",
    re.MULTILINE | re.DOTALL,
)
BRACKET = re.compile("[﴿﴾]")
AYAH_NUMBER = re.compile(r"﴿(\s*[0-9٠-٩]+\s*)﴾")
# Verse text, then what may interrupt a verse without ending it, including the
# "\x00" that verify_quran.py puts between two parts of a book. Any other
# character, such as an ellipsis or an ayah number, separates two passages.
PASSAGE_PART = re.compile(
    r"(?P<text>[\u0610-\u061a\u0621-\u065f\u0670-\u06d3\u06d6-\u06dc\u06de-\u06ed"
    r"\u08d3-\u08ff \t\u00a0]+)"
    rf"|(?P<gap>{HIDDEN}+|\x00|\[\^[^\]\s]+\]|\*+|</?[a-z][^>]*>|\n>?)"
    r"|\[[^\]]*\]|.",
    re.IGNORECASE | re.DOTALL,
)
LETTER = re.compile("[ء-غف-ي\u0671-\u06d3]")
MARK = "[\u0640\u064b-\u065f\u0670\u06d6-\u06ed\u08f0-\u08f2]*"
BASMALA = re.compile(
    MARK.join("بسم")
    + MARK
    + r"\s+"
    + MARK.join("ٱلله").replace("ٱ", "[اٱ]")
    + MARK
    # The two attributes that follow the divine name.
    + "".join(
        r"\s+" + MARK.join(word).replace("ٱ", "[اٱ]") + MARK
        for word in ("ٱلرحمن", "ٱلرحيم")
    )
)


class Quotes(NamedTuple):
    """Passages between verse brackets, and brackets without a partner.

    A passage is a list of (start, end) spans, since footnote marks and page
    breaks may stand inside it.
    """

    passages: list
    unmatched: list


def separate_notes(text: str) -> tuple[str, str]:
    """Return the page bodies and the footnotes, each hidden from the other."""
    notes, last_end = [], 0
    for match in PAGE_NOTES.finditer(text):
        notes += [HIDDEN * (match.start() - last_end), match.group()]
        last_end = match.end()
    bodies = PAGE_NOTES.sub(lambda match: HIDDEN * len(match.group()), text)
    return bodies, "".join(notes)


def split_passages(view: str, start: int, end: int) -> list:
    """Split one bracketed quotation into passages of continuous verse text."""
    passages = [[]]
    for part in PASSAGE_PART.finditer(view, start, end):
        if part["text"] and LETTER.search(part["text"]):
            text_start = part.start() + len(part[0]) - len(part[0].lstrip())
            text_end = part.start() + len(part[0].rstrip())
            basmala = BASMALA.match(view, text_start, text_end)
            if basmala:
                # It is no part of the first verse of any surah but the first.
                passages[-1].append((text_start, basmala.end()))
                passages.append([])
                following = LETTER.search(view, basmala.end(), text_end)
                text_start = following.start() if following else text_end
            if text_start < text_end:
                passages[-1].append((text_start, text_end))
        elif not part["text"] and not part["gap"]:
            passages.append([])
    return [passage for passage in passages if passage]


def find_quotes(markdown_text: str) -> Quotes:
    """Locate the quoted passages, even one that runs over a page break."""
    page_starts = [
        marker.start() for marker in PAGE_MARKER_LINE.finditer(markdown_text)
    ]
    passages, unmatched = [], []
    # Footnotes stand between the two halves of a verse that spans two pages,
    # and may quote verses of their own, so each view is read alone.
    for view in separate_notes(markdown_text):
        view = PAGE_MARKER_LINE.sub(lambda marker: HIDDEN * len(marker[0]), view)
        view = AYAH_NUMBER.sub(r"(\1)", view)
        opening = None
        for bracket in BRACKET.finditer(view):
            position = bracket.start()
            if bracket[0] == "﴿":
                if opening is not None:
                    unmatched.append(opening)
                opening = position
                continue
            if opening is None:
                unmatched.append(position)
                continue
            page_breaks = bisect_right(page_starts, position) - bisect_right(
                page_starts, opening
            )
            if page_breaks > 1:
                unmatched += [opening, position]
            else:
                passages += split_passages(view, opening + 1, position)
            opening = None
        if opening is not None:
            unmatched.append(opening)
    return Quotes(sorted(passages), sorted(unmatched))
