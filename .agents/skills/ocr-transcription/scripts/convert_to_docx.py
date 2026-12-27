import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _quality import FOOTNOTE_REFERENCE  # noqa: E402
from _quran import Quran  # noqa: E402
from _quran_font import STYLE_NAME, embed_quran_font  # noqa: E402
from _quran_quotes import find_quotes  # noqa: E402
from _shared import FOOTNOTE_DEFINITION, PAGE_MARKER_LINE  # noqa: E402

FOOTNOTE_LABEL = re.compile(r"\[\^([^\]\s]+)\]")
FOOTNOTES_SEPARATOR_LINE = re.compile(r"^--- Footnotes ---[ \t]*$", re.MULTILINE)
# CommonMark needs no blank line before headings, lists or footnotes, and never
# reads a line such as "(1) note" as a list item, unlike Pandoc's own Markdown.
INPUT_FORMAT = (
    "commonmark+footnotes+pipe_tables+hard_line_breaks+strikeout+tex_math_dollars"
    "+bracketed_spans"
)
RULE_LINE = re.compile(r"^[ \t]*(?:-+|=+)[ \t]*$")
NUMBERED_ITEM = re.compile(r"^(\d{1,9})[.)][ \t]")
LIST_CONTENT = re.compile(r"^(?:[ \t]|[-*+][ \t]|$)")
LIST_BREAK = ["", "<!-- -->", ""]
CELL_BORDER = re.compile(r"(?<!\\)\|")
CLOSED_ROW = re.compile(r".(?<!\\)\|$")
# Code and formulas come first, so that a dollar found after a number is a price.
PRICE_DOLLAR = re.compile(
    r"^```.*?^```|(`+).+?\1|\\.|\$\$.+?\$\$|(?P<price>(?<=[0-9٠-٩])\$)"
    r"|\$(?=\S)[^$\n]*(?<=\S)\$(?![0-9])",
    re.MULTILINE | re.DOTALL,
)
TABLE = re.compile(r"^\|.*\n\|[ \t:|-]+\n(?:\|.*\n)*", re.MULTILINE)
# Presentation forms are left out: "ﷺ" alone does not make a book Arabic.
ARABIC_LETTER = re.compile(r"[\u0620-\u064a\u066e-\u06d3\u0750-\u077f\u08a0-\u08c7]")
LATIN_LETTER = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f]")
# Pandoc's CommonMark reader applies Unicode NFC, which rewrites Quranic marks.
# word_languages.lua subtracts the same offset to restore the exact text.
MARK_SHIELD_OFFSET = 0xF0000
SHIELDED_MARKS = {
    mark: mark + MARK_SHIELD_OFFSET
    for mark in (*range(0x0610, 0x061B), *range(0x064B, 0x0660), 0x0670)
    + (*range(0x06D6, 0x06EE), *range(0x08CA, 0x0900))
}
TABLE_PROPERTIES = re.compile(rb"<w:tblPr>(?:<w:tblStyle [^>]*/>)?")


def scope_page_content(markdown_text: str, page_word: str) -> str:
    """Turn page markers into headings and scope repeated footnote labels.

    Transcribers number footnotes from 1 on every page; Pandoc keeps only one
    definition per label, so repeated labels would silently swap note texts.
    Unique or undefined labels stay untouched, keeping cross-page notes and
    literal text such as regex classes intact.
    """
    definitions = FOOTNOTE_DEFINITION.findall(markdown_text)
    repeated_labels = {label for label in definitions if definitions.count(label) > 1}
    page_label = "0"
    converted_lines = []

    def scoped_label(match: re.Match) -> str:
        label = match.group(1)
        if label not in repeated_labels:
            return match.group(0)
        return f"[^p{page_label}-{label}]"

    for line in markdown_text.splitlines():
        marker = PAGE_MARKER_LINE.match(line)
        if marker:
            page_label = marker.group(1)
            converted_lines.extend(["", f"###### {page_word} {page_label}", ""])
            continue
        # Word renders the notes as real footnotes, so the separator is noise.
        if FOOTNOTES_SEPARATOR_LINE.match(line):
            continue
        converted_lines.append(FOOTNOTE_LABEL.sub(scoped_label, line))
    return "\n".join(converted_lines) + "\n"


def separate_blocks(markdown_text: str) -> str:
    """Add the breaks CommonMark needs to keep tables, rules and numbers."""
    separated_lines = []
    previous_line = ""
    last_number = None
    for line in markdown_text.splitlines():
        item = NUMBERED_ITEM.match(line)
        if item:
            number = int(item.group(1))
            # One list always counts by one, so a skipped number needs a new list.
            if last_number is not None and number != last_number + 1:
                separated_lines.extend(LIST_BREAK)
            last_number = number
        elif not LIST_CONTENT.match(line):
            last_number = None
        starts_table = line.startswith("|") and not previous_line.startswith("|")
        # Directly under text, a rule would turn that text into a heading.
        if previous_line.strip() and (starts_table or RULE_LINE.match(line)):
            separated_lines.append("")
        separated_lines.append(line)
        previous_line = line
    return "\n".join(separated_lines) + "\n"


def close_table_row(row: str) -> str:
    """Add the last border when a row was written without it."""
    row = row.rstrip()
    return row if CLOSED_ROW.search(row) else f"{row} |"


def widen_table_heads(markdown_text: str) -> str:
    """Give each table head as many cells as its widest row.

    Pandoc drops the cells of any row that is wider than the head.
    """

    def widen(match: re.Match) -> str:
        lines = map(close_table_row, match.group(0).splitlines())
        head, separator, *rows = lines
        head_width = len(CELL_BORDER.findall(head))
        widest = max(len(CELL_BORDER.findall(row)) for row in (head, *rows))
        added_cells = widest - head_width
        head += "  |" * added_cells
        separator += " --- |" * added_cells
        return "\n".join([head, separator, *rows]) + "\n"

    return TABLE.sub(widen, markdown_text)


def keep_unlinked_notes(markdown_text: str) -> str:
    """Leave notes that nothing refers to as text, since Pandoc drops them."""
    references = set(FOOTNOTE_REFERENCE.findall(markdown_text))
    defined_labels = set()

    def keep_as_text(match: re.Match) -> str:
        label = match.group(1)
        is_linked = label in references and label not in defined_labels
        defined_labels.add(label)
        return match.group(0) if is_linked else f"\n\\{match.group(0)}"

    return FOOTNOTE_DEFINITION.sub(keep_as_text, markdown_text)


def escape_prices(markdown_text: str) -> str:
    """Keep the dollar of "5$" from opening a formula that ends at the next one."""
    return PRICE_DOLLAR.sub(
        lambda match: r"\$" if match["price"] else match[0], markdown_text
    )


def style_verses(markdown_text: str) -> str:
    """Give the verse style to the passages written in the Complex's own text.

    Its font draws the common sukun as the sign of a silent letter, so verses in
    any other encoding, or in another riwayah, keep the font of the book.
    """
    if "﴿" not in markdown_text:
        return markdown_text
    mushaf_text = Quran().text
    spans = [
        span
        for passage in find_quotes(markdown_text).passages
        for span in passage
        if markdown_text[slice(*span)] in mushaf_text
    ]
    # A note may quote a verse between the halves of another one.
    for start, end in sorted(spans, reverse=True):
        styled = f'[{markdown_text[start:end]}]{{custom-style="{STYLE_NAME}"}}'
        markdown_text = markdown_text[:start] + styled + markdown_text[end:]
    return markdown_text


def prepare_markdown(markdown_text: str, page_word: str) -> str:
    """Return the temporary Markdown that Pandoc reads."""
    scoped_text = scope_page_content(
        style_verses(escape_prices(markdown_text)), page_word
    )
    separated_text = separate_blocks(keep_unlinked_notes(scoped_text))
    return widen_table_heads(separated_text).translate(SHIELDED_MARKS)


def detect_direction(markdown_text: str) -> str:
    """Return the direction of the script that most letters belong to."""
    book_text = FOOTNOTE_LABEL.sub("", PAGE_MARKER_LINE.sub("", markdown_text))
    book_text = FOOTNOTES_SEPARATOR_LINE.sub("", book_text)
    arabic_count = len(ARABIC_LETTER.findall(book_text))
    latin_count = len(LATIN_LETTER.findall(book_text))
    return "rtl" if arabic_count > latin_count else "ltr"


def set_tables_right_to_left(parts: dict[str, bytes]) -> None:
    """Start table columns from the right, which Pandoc does not do (#7695)."""
    for name in ("word/document.xml", "word/footnotes.xml"):
        if name in parts:
            parts[name] = TABLE_PROPERTIES.sub(
                lambda match: match.group(0) + b"<w:bidiVisual />", parts[name]
            )


def finish_docx(docx_path: str, direction: str) -> None:
    """Add to the Word file what Pandoc cannot write."""
    with zipfile.ZipFile(docx_path) as document:
        parts = {name: document.read(name) for name in document.namelist()}
    if direction == "rtl":
        set_tables_right_to_left(parts)
    if f'w:styleId="{STYLE_NAME}"'.encode() in parts["word/styles.xml"]:
        embed_quran_font(parts)
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as document:
        for name, content in parts.items():
            document.writestr(name, content)


def find_pandoc():
    """Find pandoc in PATH or common installation locations."""
    # Check standard PATH
    pandoc_path = shutil.which("pandoc")
    if pandoc_path:
        return "pandoc"

    # Environment-based paths work even before a restarted shell sees PATH.
    program_files = os.environ.get("ProgramFiles", "")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", "")
    local_app_data = os.environ.get("LOCALAPPDATA", "")

    possible_paths = []
    if program_files:
        possible_paths.append(os.path.join(program_files, "Pandoc", "pandoc.exe"))
    if program_files_x86:
        possible_paths.append(os.path.join(program_files_x86, "Pandoc", "pandoc.exe"))
    if local_app_data:
        possible_paths.append(os.path.join(local_app_data, "Pandoc", "pandoc.exe"))

    possible_paths.append(os.path.expandvars("%LOCALAPPDATA%\\Pandoc\\pandoc.exe"))

    for path in possible_paths:
        if path and os.path.exists(path):
            return path

    return None


def markdown_to_docx(
    md_path: str, docx_path: str, direction: str = "auto", language: str = "en-US"
) -> bool:
    """Converts a Markdown file into a Word Document (.docx) using Pandoc."""
    if not os.path.exists(md_path):
        print(f"Error: Markdown file not found at {md_path}", file=sys.stderr)
        return False

    if os.path.exists(docx_path):
        raise FileExistsError(
            f"Output docx file already exists and will not be overwritten: {docx_path}"
        )

    output_dir = os.path.dirname(docx_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    pandoc_bin = find_pandoc()
    if not pandoc_bin:
        print(
            "Error: Pandoc is required but was not found. "
            "No installation was attempted.",
            file=sys.stderr,
        )
        print(
            "Install it from https://pandoc.org/installing.html or run: "
            "winget install JohnMacFarlane.Pandoc",
            file=sys.stderr,
        )
        return False

    script_dir = os.path.dirname(os.path.abspath(__file__))
    reference_doc_path = os.path.join(script_dir, "reference.docx")

    output_filename = os.path.splitext(os.path.basename(docx_path))[0]
    with open(md_path, "r", encoding="utf-8-sig") as markdown_file:
        markdown_text = markdown_file.read()
    if direction == "auto":
        direction = detect_direction(markdown_text)
    page_word = "صفحة" if direction == "rtl" else "Page"
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        prefix=f".{output_filename}.",
        suffix=".tmp.md",
        dir=output_dir or ".",
        delete=False,
    ) as prepared_file:
        prepared_file.write(prepare_markdown(markdown_text, page_word))
    prepared_md_path = prepared_file.name

    temporary_file = tempfile.NamedTemporaryFile(
        prefix=f".{output_filename}.",
        suffix=".tmp.docx",
        dir=output_dir or ".",
        delete=False,
    )
    temp_docx_path = temporary_file.name
    temporary_file.close()

    pandoc_command = [
        pandoc_bin,
        prepared_md_path,
        "-o",
        temp_docx_path,
        "-f",
        INPUT_FORMAT,
        "--lua-filter",
        os.path.join(script_dir, "word_languages.lua"),
        "-M",
        f"dir={direction}",
        "-M",
        f"lang={'ar-SA' if direction == 'rtl' else language}",
        "-M",
        f"latin-lang={language}",
    ]
    print(f"Document direction: {direction}. Latin text language: {language}.")

    if os.path.exists(reference_doc_path):
        pandoc_command.extend(["--reference-doc", reference_doc_path])
        print(f"Using reference document for styling: {reference_doc_path}")

    print(f"Executing: {' '.join(pandoc_command)}")
    try:
        completed_process = subprocess.run(
            pandoc_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
        )
        if completed_process.returncode != 0:
            print(
                f"Pandoc error (Code {completed_process.returncode}): "
                f"{completed_process.stderr}",
                file=sys.stderr,
            )
            return False
        if not os.path.exists(temp_docx_path):
            print(
                "Error: Pandoc reported success but temp output file was not found.",
                file=sys.stderr,
            )
            return False
        if completed_process.stderr:
            print(completed_process.stderr.rstrip(), file=sys.stderr)
        finish_docx(temp_docx_path, direction)
        os.replace(temp_docx_path, docx_path)
        print(f"Success: Converted '{md_path}' to '{docx_path}' using Pandoc.")
        return True
    except OSError as error:
        print(f"Error executing Pandoc conversion: {error}", file=sys.stderr)
        return False
    finally:
        for temporary_path in (temp_docx_path, prepared_md_path):
            if os.path.exists(temporary_path):
                try:
                    os.remove(temporary_path)
                except OSError as cleanup_error:
                    print(
                        f"Warning: Failed to remove temporary file: {cleanup_error}",
                        file=sys.stderr,
                    )


if __name__ == "__main__":
    # Force UTF-8 for stdout to prevent Windows encoding errors
    if sys.stdout.encoding != "utf-8":
        import io

        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

    import argparse

    parser = argparse.ArgumentParser(
        description="Convert Markdown to Word Document (.docx) using Pandoc."
    )
    parser.add_argument("input_md", help="Path to the input Markdown file.")
    parser.add_argument("output_docx", help="Path to the output Word Document (.docx).")

    parser.add_argument(
        "--dir",
        choices=("auto", "ltr", "rtl"),
        default="auto",
        help="Document direction (default: auto, by the majority of letters).",
    )
    parser.add_argument(
        "--lang",
        default="en-US",
        help="Language of the Latin-script text, e.g. de-DE (default: en-US).",
    )

    args = parser.parse_args()
    try:
        success = markdown_to_docx(args.input_md, args.output_docx, args.dir, args.lang)
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile) as error:
        print(f"Error: {error}", file=sys.stderr)
        success = False
    sys.exit(0 if success else 1)
