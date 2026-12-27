"""Check the quoted verses of a validated transcription, before it is merged.

With --apply, a passage that agrees with the muṣḥaf takes the text of the King
Fahd Complex. A passage that differs is only reported, for a look at its page.
"""

import argparse
import json
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quran import Match, Quran  # noqa: E402
from _quran_quotes import find_quotes  # noqa: E402
from _shared import (  # noqa: E402
    PAGE_MARKER_LINE,
    QURAN_REPORT_FILENAME,
    write_text_atomic,
)

# Stands on a line of its own between two parts, and never in their text.
PART_BREAK = "\n\x00\n"
REPLACED_HEADING = "## ما استُبدل به نص المجمع"
MAX_QUOTE_LENGTH = 80


class Verification(NamedTuple):
    """The text after replacement, and the report lines of every finding."""

    text: str
    counts: Counter
    review: list[str]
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


def verify_text(text: str, quran: Quran, replaces: bool) -> Verification:
    """Compare every passage, and replace the agreeing ones when allowed."""
    markers = list(PAGE_MARKER_LINE.finditer(text))
    marker_starts = [marker.start() for marker in markers]

    def page_at(position: int) -> str:
        index = bisect_right(marker_starts, position)
        return markers[index - 1].group(1) if index else "?"

    counts, findings, replaced, edits = Counter(), [], [], []
    quotes = find_quotes(text)
    for position in quotes.unmatched:
        counts["unmatched"] += 1
        line = f"قوس بلا نظير: «{shorten(text[slice(position, position + 60)])}»"
        findings.append((position, line))
    for spans in quotes.passages:
        pieces = tuple(text[start:end] for start, end in spans)
        match = quran.compare(pieces)
        counts[match.kind] += 1
        position = spans[0][0]
        if match.kind in ("differs", "absent"):
            findings.append((position, describe_finding(match, " ".join(pieces))))
        if not replaces:
            continue
        for (start, end), piece, printed in zip(spans, pieces, match.texts):
            if piece != printed:
                counts["replaced"] += 1
                edits.append((start, end, printed))
                replaced.append(f"- صفحة {page_at(start)}: «{piece}» ← «{printed}»")
    # From the end, so that earlier positions stay true.
    for start, end, printed in reversed(edits):
        text = text[:start] + printed + text[end:]
    review = [f"- صفحة {page_at(start)}: {line}" for start, line in sorted(findings)]
    return Verification(text, counts, review, replaced)


def read_part_paths(progress_path: Path) -> list[Path]:
    """Return the validated part files in order, or raise if any is not ready."""
    chunks = json.loads(progress_path.read_text(encoding="utf-8"))["chunks"]
    waiting = [chunk["part"] for chunk in chunks if chunk["status"] != "completed"]
    if waiting or not chunks:
        raise ValueError(f"Run validate_chunk.py first; parts not ready: {waiting}")
    return [progress_path.parent / Path(chunk["output_file"]).name for chunk in chunks]


def read_earlier_replacements(report_path: Path) -> list[str]:
    """Return the replacements of earlier runs, which the text no longer shows."""
    try:
        report = report_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return report.partition(REPLACED_HEADING)[2].split("\n")[1:-1]


def verify_run(progress_path: Path, applies: bool, riwayah: str) -> None:
    """Verify every part of a run, then save and print the report."""
    part_paths = read_part_paths(progress_path)
    # Joined, so that a verse may run over from one part to the next.
    text = PART_BREAK.join(path.read_text(encoding="utf-8") for path in part_paths)
    replaces = applies and riwayah == "hafs"
    result = verify_text(text, Quran(), replaces)
    if result.text != text:
        for path, part_text in zip(part_paths, result.text.split(PART_BREAK)):
            write_text_atomic(path, part_text)

    counts = result.counts
    summary = (
        f"الموافق للمصحف: {counts['agrees']}، واستُبدل الآن: {counts['replaced']}. "
        f"وما تعددت صوره فتُرك كما كُتب: {counts['ambiguous']}. "
        f"والمخالف: {counts['differs']}، وما ليس في المصحف: {counts['absent']}، "
        f"والأقواس بلا نظير: {counts['unmatched']}."
    )
    report_path = progress_path.parent / QURAN_REPORT_FILENAME
    replaced = read_earlier_replacements(report_path) + result.replaced
    sections = ["# تقرير الآيات", summary, "## ما يُراجع", *result.review]
    write_text_atomic(
        report_path, "\n".join([*sections, REPLACED_HEADING, *replaced]) + "\n"
    )
    print(summary)
    # In another riwayah most differences are its own readings.
    if riwayah == "hafs":
        print("\n".join(result.review))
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
        help="Replace the agreeing passages with the text of the Complex.",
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
