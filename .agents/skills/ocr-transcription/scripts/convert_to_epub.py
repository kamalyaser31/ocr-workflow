"""Convert a transcription to an accessible EPUB 3 book with Pandoc.

Pandoc builds the book; this script adds what it leaves out: the direction of
every file, the list of printed pages and the way back from each footnote.
"""

import argparse
import html
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from _quran_font import FONT_PATH, STYLE_NAME  # noqa: E402
from convert_to_docx import (  # noqa: E402
    INPUT_FORMAT,
    detect_direction,
    find_pandoc,
    prepare_markdown,
)

# epub_pages.lua looks for this word, which no book prints as a heading.
PAGE_WORD = "ocr-page"
PACKAGE = "EPUB/content.opf"
NAVIGATION = "EPUB/nav.xhtml"
CHAPTER = re.compile(r"EPUB/(text/ch\d+\.xhtml)")
CARRIED_PAGES = re.compile(r'<section [^>]*data-pages="([\d -]+)"[^>]*>')
# Pandoc copies these from a heading to the whole section under it.
SECTION_EXTRAS = re.compile(r'(<section [^>]*?) (?:dir|data-pages)="[^"]*"')
HEADING_PAGES = re.compile(r'(<h1[^>]*?) data-pages="[^"]*"')
PAGE_BREAK = re.compile(r'<div id="(page-(\d+)[^"]*)"[^>]* role="doc-pagebreak"')
HEADING = re.compile(r"<h[1-6][^>]*>(.*?)</h[1-6]>", re.DOTALL)
FILE_TITLE = re.compile(r"<title>.*?</title>", re.DOTALL)
# Pandoc before 3.9 opens the note with a link back of its own, which is dropped.
FOOTNOTE = re.compile(
    r'(<aside [^>]*id="fn(\d+)"[^>]*>\s*)'
    r'(<p>(?:<a [^>]*class="footnote-back"[^>]*>\d+</a>\.\s?)?)?'
)
LABELS = {
    "rtl": {
        "pages": "صفحات الكتاب المطبوع",
        "back": "رجوع إلى موضع الحاشية",
        "summary": "كتاب نصي، يُتنقل فيه بالعناوين وأرقام صفحات المطبوع والحواشي.",
    },
    "ltr": {
        "pages": "Pages of the printed book",
        "back": "Back to note reference",
        "summary": "A text book with navigation by headings, print pages and notes.",
    },
}


def finish_chapter(xhtml: str, direction: str) -> str:
    """Add to one content file what Pandoc leaves out."""

    def release_pages(match: re.Match) -> str:
        breaks = "".join(
            f'<div id="page-{label}" role="doc-pagebreak" '
            f'aria-label="{label.partition("-")[0]}" epub:type="pagebreak"></div>\n'
            for label in match[1].split()
        )
        return breaks + match[0]

    def add_way_back(match: re.Match) -> str:
        opening, number, paragraph = match.groups()
        link = (
            f'<p><a href="#fnref{number}" role="doc-backlink" '
            f'title="{LABELS[direction]["back"]} {number}">{number}.</a> '
        )
        return opening + link + ("" if paragraph else "</p>")

    xhtml = CARRIED_PAGES.sub(release_pages, xhtml)
    for copied in (SECTION_EXTRAS, SECTION_EXTRAS, HEADING_PAGES):
        xhtml = copied.sub(r"\1", xhtml)
    xhtml = FOOTNOTE.sub(add_way_back, xhtml)
    heading = HEADING.search(xhtml)
    if heading:
        title = re.sub("<[^>]+>", "", heading[1])
        xhtml = FILE_TITLE.sub(lambda _: f"<title>{title}</title>", xhtml, count=1)
    return xhtml


def set_direction(xhtml: str, direction: str) -> str:
    """Give the root element the direction of the book, if it has none."""
    root = re.search("<html[^>]*>", xhtml)[0]
    if " dir=" in root:
        return xhtml
    return xhtml.replace(root, f'{root[:-1]} dir="{direction}">', 1)


def list_pages(chapters: dict[str, str]) -> list[tuple[str, str]]:
    """Return the link and number of every page break, in reading order."""
    pages = []
    for name, xhtml in chapters.items():
        file_path = CHAPTER.fullmatch(name)[1]
        for identifier, number in PAGE_BREAK.findall(xhtml):
            pages.append((f"{file_path}#{identifier}", number))
    return pages


def finish_epub(epub_path: Path, title: str, direction: str) -> int:
    """Complete the book that Pandoc wrote, and return its number of pages."""
    with zipfile.ZipFile(epub_path) as book:
        parts = {name: book.read(name) for name in book.namelist()}
    texts = {
        name: content.decode("utf-8")
        for name, content in parts.items()
        if name.endswith(".xhtml") or name == PACKAGE
    }
    for name, text in texts.items():
        if CHAPTER.fullmatch(name):
            text = finish_chapter(text, direction)
        if name != PACKAGE:
            texts[name] = set_direction(text, direction)

    pages = list_pages(
        {name: text for name, text in texts.items() if CHAPTER.fullmatch(name)}
    )
    if pages:
        items = "\n".join(
            f'<li><a href="{link}">{number}</a></li>' for link, number in pages
        )
        page_list = (
            '<nav epub:type="page-list" role="doc-pagelist">'
            f"<h2>{LABELS[direction]['pages']}</h2>\n<ol>\n{items}\n</ol></nav>\n"
        )
        metadata = (
            '<meta property="schema:accessibilityFeature">pageBreakMarkers</meta>\n'
            '<meta property="schema:accessibilityFeature">pageNavigation</meta>\n'
            f'<meta property="pageBreakSource">{html.escape(title)}</meta>\n'
        )
        texts[NAVIGATION] = texts[NAVIGATION].replace("</body>", f"{page_list}</body>")
        texts[PACKAGE] = texts[PACKAGE].replace("</metadata>", f"{metadata}</metadata>")

    if "<math" in texts[NAVIGATION]:
        # Pandoc declares formulas in the chapters, but not in the contents.
        texts[PACKAGE] = texts[PACKAGE].replace(
            'properties="nav"', 'properties="nav mathml"'
        )

    with zipfile.ZipFile(epub_path, "w", zipfile.ZIP_DEFLATED) as book:
        for name, content in parts.items():
            # The format requires the first file, its type, to be uncompressed.
            method = zipfile.ZIP_STORED if name == "mimetype" else None
            book.writestr(name, texts.get(name, content), method)
    return len(pages)


def build_command(
    pandoc: str, prepared_path: Path, title: str, direction: str, language: str
) -> list[str]:
    """Return the Pandoc command that writes the book beside its input."""
    command = [pandoc, str(prepared_path), "-t", "epub3", "-f", INPUT_FORMAT]
    command += ["-o", str(prepared_path.with_suffix(".epub"))]
    for filter_name in ("epub_pages.lua", "word_languages.lua"):
        command += ["--lua-filter", str(SCRIPT_DIR / filter_name)]
    metadata = {
        "title": title,
        "dir": direction,
        "page-progression-direction": direction,
        "lang": "ar" if direction == "rtl" else language,
        "latin-lang": language,
        "accessibilitySummary": LABELS[direction]["summary"],
    }
    for name, value in metadata.items():
        command += ["-M", f"{name}={value}"]
    command += ["--epub-title-page=false", "--css", str(SCRIPT_DIR / "epub.css")]
    if f'custom-style="{STYLE_NAME}"' in prepared_path.read_text(encoding="utf-8"):
        command += ["--css", str(SCRIPT_DIR / "epub_quran.css")]
        command += ["--epub-embed-font", str(FONT_PATH)]
    return command


def markdown_to_epub(
    markdown_path: Path, epub_path: Path, title: str, direction: str, language: str
) -> None:
    """Write the book, or raise without leaving a partial file."""
    if epub_path.exists():
        raise FileExistsError(f"Output exists and is not overwritten: {epub_path}")
    pandoc = find_pandoc()
    if not pandoc:
        raise FileNotFoundError(
            "Pandoc is required but was not found. No installation was attempted. "
            "Install it with: winget install JohnMacFarlane.Pandoc"
        )
    markdown_text = markdown_path.read_text(encoding="utf-8-sig")
    if direction == "auto":
        direction = detect_direction(markdown_text)
    title = title or epub_path.stem.replace("_", " ")
    epub_path.parent.mkdir(parents=True, exist_ok=True)
    # In the output folder, so that the finished book moves in one step.
    with tempfile.TemporaryDirectory(prefix=".epub-", dir=epub_path.parent) as folder:
        prepared_path = Path(folder) / "book.md"
        prepared_path.write_text(
            prepare_markdown(markdown_text, PAGE_WORD), encoding="utf-8"
        )
        command = build_command(pandoc, prepared_path, title, direction, language)
        process = subprocess.run(
            command, capture_output=True, encoding="utf-8", errors="replace"
        )
        if process.returncode:
            raise RuntimeError(f"Pandoc failed: {process.stderr.strip()}")
        if process.stderr:
            print(process.stderr.rstrip(), file=sys.stderr)
        built_path = prepared_path.with_suffix(".epub")
        page_count = finish_epub(built_path, title, direction)
        os.replace(built_path, epub_path)
    print(f"Success: '{epub_path}', direction {direction}, {page_count} pages.")


def main() -> int:
    """Run the command line."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Convert a transcription to an accessible EPUB 3 book."
    )
    parser.add_argument("input_md", type=Path, help="Path to the Markdown file.")
    parser.add_argument("output_epub", type=Path, help="Path to the EPUB file.")
    parser.add_argument(
        "--title", help="Title of the book (default: the output file name)."
    )
    parser.add_argument(
        "--dir",
        choices=("auto", "ltr", "rtl"),
        default="auto",
        help="Book direction (default: auto, by the majority of letters).",
    )
    parser.add_argument(
        "--lang",
        default="en-US",
        help="Language of the Latin-script text, e.g. de-DE (default: en-US).",
    )
    args = parser.parse_args()
    try:
        markdown_to_epub(
            args.input_md, args.output_epub, args.title, args.dir, args.lang
        )
    except (OSError, UnicodeDecodeError, RuntimeError, zipfile.BadZipFile) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
