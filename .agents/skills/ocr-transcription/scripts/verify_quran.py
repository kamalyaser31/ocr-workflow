"""Check the quoted verses of a validated transcription, before it is merged.

With --apply, a passage that agrees with the muṣḥaf takes the text of the King
Fahd Complex, and so does a long one with a single misread letter or mark. The
rest is left as written and only reported.
"""

import argparse
import json
import re
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quran import Match, Quran  # noqa: E402
from _quran_quotes import find_quotes, separate_notes  # noqa: E402
from _shared import (  # noqa: E402
    PAGE_MARKER_LINE,
    QURAN_REPORT_FILENAME,
    write_text_atomic,
)

# Stands on a line of its own between two parts, and never in their text.
PART_BREAK = "\n\x00\n"
CORRECTED_HEADING = "## ما صُحح من المصحف"
REPLACED_HEADING = "## ما استُبدل به نص المجمع"
MAX_QUOTE_LENGTH = 80
MIN_WORDS_TO_CORRECT = 4
CONTEXT_LENGTH = 100
# A verse left open at the end of a page, then a page that opens it once more.
REOPENED_VERSE = re.compile(
    r"﴿(?:(?!^--- Page )[^﴿﴾])*^--- Page [0-9]+ ---\s*"
    r"(?P<repeated>﴿)(?!\s*[0-9٠-٩]+\s*﴾)",
    re.MULTILINE,
)
MARKS = re.compile("[\u0640\u064b-\u065f\u0670]")
# Names of readers and their narrators, and talk of mistakes in reciting or an
# exercise to correct them: beside them, a form that differs is most likely meant.
READING_TALK = re.compile(
    "قرأ|قراء|قرئ|رواية|خطأ|أخطاء|لحن|الصواب|ورش|قالون|نافع|البزي|قنبل|ابن كثير"
    "|أب[وي] عمرو|الدوري|السوسي|ابن عامر|هشام|ابن ذكوان|عاصم|شعبة|حمزة|خلاد"
    r"|\bخلف\b|الكسائي|أب[وي] جعفر|يعقوب|غلط|\b(?:صوب|صحح)(?:ي|وا)?\b"
)


class Verification(NamedTuple):
    """The text after replacement, and the report lines of every finding."""

    text: str
    counts: Counter
    review: list[str]
    corrected: list[str]
    replaced: list[str]


def shorten(quote: str) -> str:
    """Keep a report line short."""
    quote = " ".join(quote.split())
    if len(quote) <= MAX_QUOTE_LENGTH:
        return quote
    return quote[:MAX_QUOTE_LENGTH].rsplit(" ", 1)[0] + " …"


def describe_finding(match: Match, quote: str) -> str:
    """Say how one passage departs from the muṣḥaf."""
    if match.kind == "absent":
        return f"ليس في المصحف: «{shorten(quote)}»"
    place = match.place or "مواضع متعددة"
    details = []
    for written, printed in match.differences:
        if not printed:
            details.append(f"زائد «{written}»")
        elif not written:
            details.append(f"ناقص «{printed}»")
        else:
            details.append(f"المكتوب «{written}» وفي المصحف «{printed}»")
    return f"({place}) {'؛ '.join(details)}"


def is_transcription_slip(match: Match, quote: str, context: str) -> bool:
    """Tell whether one letter or mark of a long quote was misread, not printed so.

    Another reading, or a form that the author means to discuss, is shown in a
    short quote, or beside the name of its reader or the word for a mistake.
    """
    return (
        match.kind == "differs"
        and bool(match.texts)
        and len(quote.split()) >= MIN_WORDS_TO_CORRECT
        # More than one letter may be another word, or a verse next to the right one.
        and match.distance == 1
        and not READING_TALK.search(MARKS.sub("", context))
    )


def join_reopened_verses(text: str) -> str:
    """Drop the bracket that a page adds before the rest of an open verse.

    The page is often another subagent's, which cannot see the first half.
    """
    bodies, _ = separate_notes(text)
    repeated = [match.start("repeated") for match in REOPENED_VERSE.finditer(bodies)]
    for position in reversed(repeated):
        text = text[:position] + text[position + 1 :]
    return text


def verify_text(text: str, quran: Quran, replaces: bool) -> Verification:
    """Compare every passage, and take the text of the Complex when allowed."""
    markers = list(PAGE_MARKER_LINE.finditer(text))
    marker_starts = [marker.start() for marker in markers]

    def on_page(position: int, line: str) -> str:
        index = bisect_right(marker_starts, position)
        page = markers[index - 1].group(1) if index else "?"
        return f"- صفحة {page}: {line}"

    passages, unmatched = find_quotes(text)
    counts, edits, corrected = Counter(unmatched=len(unmatched)), [], []
    review = [
        (position, f"قوس بلا نظير: «{shorten(text[slice(position, position + 60)])}»")
        for position in unmatched
    ]
    for spans in passages:
        start, end = spans[0][0], spans[-1][1]
        pieces = tuple(text[slice(*span)] for span in spans)
        quote = " ".join(pieces)
        match = quran.compare(pieces)
        before = text[slice(max(start - CONTEXT_LENGTH, 0), start)]
        context = before + text[slice(end, end + CONTEXT_LENGTH)]
        is_slip = replaces and is_transcription_slip(match, quote, context)
        counts["corrected" if is_slip else match.kind] += 1
        if is_slip:
            corrected.append(on_page(start, describe_finding(match, quote)))
        elif match.kind in ("differs", "absent"):
            review.append((start, describe_finding(match, quote)))
        if is_slip or (replaces and match.kind == "agrees"):
            edits += [(*span, printed) for span, printed in zip(spans, match.texts)]

    # Sorted, since a note may quote a verse between the halves of another one.
    edits = sorted(edit for edit in edits if text[slice(*edit[:2])] != edit[2])
    # The corrected passages have a count of their own.
    counts["replaced"] = len(edits) - counts["corrected"]
    replaced = [
        on_page(start, f"«{text[start:end]}» ← «{printed}»")
        for start, end, printed in edits
    ]
    review = [on_page(*finding) for finding in sorted(review)]
    # From the end, so that earlier positions stay true.
    for start, end, printed in reversed(edits):
        text = text[:start] + printed + text[end:]
    return Verification(text, counts, review, corrected, replaced)


def read_part_paths(progress_path: Path) -> list[Path]:
    """Return the validated part files in order, or raise if any is not ready."""
    chunks = json.loads(progress_path.read_text(encoding="utf-8"))["chunks"]
    waiting = [chunk["part"] for chunk in chunks if chunk["status"] != "completed"]
    if waiting or not chunks:
        raise ValueError(f"Run validate_chunk.py first; parts not ready: {waiting}")
    return [progress_path.parent / Path(chunk["output_file"]).name for chunk in chunks]


def read_earlier_lines(report_path: Path, heading: str) -> list[str]:
    """Return a section of the last report, which the text no longer shows."""
    try:
        report = report_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    section = report.partition(f"{heading}\n")[2].partition("## ")[0]
    return section.splitlines()


def verify_run(progress_path: Path, applies: bool, riwayah: str) -> None:
    """Verify every part of a run, then save and print the report."""
    part_paths = read_part_paths(progress_path)
    # Joined, so that a verse may run over from one part to the next.
    text = PART_BREAK.join(path.read_text(encoding="utf-8") for path in part_paths)
    replaces = applies and riwayah == "hafs"
    result = verify_text(
        join_reopened_verses(text) if replaces else text, Quran(), replaces
    )
    if result.text != text:
        for path, part_text in zip(part_paths, result.text.split(PART_BREAK)):
            write_text_atomic(path, part_text)

    counts = result.counts
    summary = (
        f"الموافق للمصحف: {counts['agrees']}، واستُبدل الآن: {counts['replaced']}. "
        f"وما تعددت صوره فتُرك كما كُتب: {counts['ambiguous']}. "
        f"وما صُحح من المصحف: {counts['corrected']}. "
        f"والمخالف المتروك: {counts['differs']}، "
        f"وما ليس في المصحف: {counts['absent']}، "
        f"والأقواس بلا نظير: {counts['unmatched']}."
    )
    report_path = progress_path.parent / QURAN_REPORT_FILENAME
    lines = ["# تقرير الآيات", summary, "## ما خالف وتُرك كما كُتب", *result.review]
    for heading, new_lines in (
        (CORRECTED_HEADING, result.corrected),
        (REPLACED_HEADING, result.replaced),
    ):
        lines += [heading, *read_earlier_lines(report_path, heading), *new_lines]
    write_text_atomic(report_path, "\n".join(lines) + "\n")
    print(summary)
    # In another riwayah most differences are its own readings.
    if riwayah == "hafs":
        for title, found in (("صُحح", result.corrected), ("تُرك", result.review)):
            if found:
                print(f"{title}:", *found, sep="\n")
    print(f"Report: {report_path}")


def main() -> int:
    """Run the command line."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Check quoted verses against the King Fahd Complex text."
    )
    parser.add_argument(
        "--progress",
        type=Path,
        default=Path("output_parts") / "progress.json",
        help="Tracker path (default: output_parts/progress.json).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Give agreeing and misread passages the text of the Complex.",
    )
    parser.add_argument(
        "--riwayah",
        choices=("hafs", "other"),
        default="hafs",
        help="With 'other', nothing is replaced, even with --apply.",
    )
    args = parser.parse_args()
    try:
        verify_run(args.progress, args.apply, args.riwayah)
    except (OSError, KeyError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
