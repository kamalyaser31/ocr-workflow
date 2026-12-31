"""Collect chosen pages of a book into one small PDF, to be read only once."""

import argparse
import json
import sys
from pathlib import Path

from pypdf import PdfWriter

# Ensure local scripts directory is in sys.path for importing local modules
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quality import split_pages  # noqa: E402
from _shared import (  # noqa: E402
    SAMPLE_FILENAME,
    SAMPLE_TEXT_FILENAME,
    group_contiguous,
    parse_pages,
    write_text_atomic,
)
from splitt_pdf import safe_load_pdf  # noqa: E402

MAX_SAMPLE_PAGES = 20
DEFAULT_GROUP_SIZE = 4


def load_split_state(progress_path: Path) -> dict:
    """Load the state of a run that was split from a PDF."""
    if not progress_path.is_file():
        raise FileNotFoundError(f"{progress_path} not found. Split the PDF first.")
    progress_data = json.loads(progress_path.read_text(encoding="utf-8"))
    if progress_data.get("pipeline") == "images":
        raise ValueError(
            "This run has page images. Read the sample pages from output_images."
        )
    return progress_data


def default_sample(progress_data: dict) -> list[int]:
    """Take runs of pages from the start, middle and end of the selection."""
    selected = [
        page
        for chunk in progress_data["chunks"]
        for page in range(chunk["start_page"], chunk["end_page"] + 1)
    ]
    last_start = max(len(selected) - DEFAULT_GROUP_SIZE, 0)
    starts = (0, last_start // 2, last_start)
    return sorted(
        {page for start in starts for page in selected[start:][:DEFAULT_GROUP_SIZE]}
    )


def describe_mapping(pages: list[int]) -> list[str]:
    """Pair each run of sample pages with its pages in the book."""
    lines = []
    sample_start = 1
    for book_start, book_end in group_contiguous(pages):
        sample_end = sample_start + book_end - book_start
        lines.append(
            f"Sample pages {sample_start}-{sample_end} = "
            f"book pages {book_start}-{book_end}"
        )
        sample_start = sample_end + 1
    return lines


def comparison_sample(progress_path: Path, progress_data: dict) -> dict[int, str]:
    """Take from every part the transcribed page nearest to its middle."""
    sample = {}
    for chunk in progress_data["chunks"]:
        if chunk["status"] != "completed":
            raise ValueError(f"Run validate_chunk.py first; part {chunk['part']}.")
        part_path = progress_path.parent / Path(chunk["output_file"]).name
        pages = split_pages(part_path.read_text(encoding="utf-8"))
        # A page that holds a tag alone has no text to compare.
        written = [page for page in pages if not page[1].strip().startswith("[صفحة")]
        middle = (chunk["start_page"] + chunk["end_page"]) / 2
        if written:
            number, body = min(written, key=lambda page: abs(page[0] - middle))
            sample[number] = body
    return sample


def choose_pages(pages_str: str | None, progress_data: dict, total: int) -> list[int]:
    """Return the requested or default pages for the decision sample."""
    if not pages_str:
        return default_sample(progress_data)
    pages = parse_pages(pages_str, total)
    if len(pages) > MAX_SAMPLE_PAGES:
        raise ValueError(
            f"{len(pages)} pages requested; a sample holds at most "
            f"{MAX_SAMPLE_PAGES}. Choose fewer pages."
        )
    return pages


def write_sample(
    progress_path: Path, pages_str: str | None, compares: bool
) -> list[int]:
    """Write the chosen pages, replacing any earlier sample."""
    progress_data = load_split_state(progress_path)
    reader, total_pages = safe_load_pdf(progress_data["source_file"])
    if compares:
        sample = comparison_sample(progress_path, progress_data)
        pages = list(sample)
    else:
        pages = choose_pages(pages_str, progress_data, total_pages)
    if not pages:
        raise ValueError("The selection contains no valid document pages.")
    writer = PdfWriter()
    for page_number in pages:
        writer.add_page(reader.pages[page_number - 1])
    sample_path = progress_path.parent / SAMPLE_FILENAME
    with sample_path.open("wb") as sample_file:
        writer.write(sample_file)
    print(f"Created: {sample_path}")
    if compares:
        text_path = progress_path.parent / SAMPLE_TEXT_FILENAME
        marked = (
            f"--- Page {page} ---{body.rstrip()}" for page, body in sample.items()
        )
        write_text_atomic(text_path, "\n\n".join(marked) + "\n")
        print(f"Created: {text_path}")
    return pages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--pages",
        default=None,
        help="Book pages to collect, e.g. '1-4,27-32'. By default, four pages "
        "each from the start, middle and end of the selection.",
    )
    selection.add_argument(
        "--compare",
        action="store_true",
        help="Collect one page of every validated part, and its transcription, "
        "to compare them.",
    )
    args = parser.parse_args()
    progress_path = Path("output_parts").resolve() / "progress.json"
    try:
        pages = write_sample(progress_path, args.pages, args.compare)
    except (KeyError, OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print("\n".join(describe_mapping(pages)))
    print(f"Read it once, in a single call: pages 1-{len(pages)}.")
    return 0


if __name__ == "__main__":
    # A redirected Windows console may not encode Arabic paths.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
