import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import FOOTNOTE_DEFINITION, PAGE_MARKER_LINE  # noqa: E402

FOOTNOTE_LABEL = re.compile(r"\[\^([^\]\s]+)\]")
FOOTNOTES_SEPARATOR_LINE = re.compile(r"^--- Footnotes ---[ \t]*$")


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


def has_arabic(md_path: str) -> bool:
    """Detect if the input file contains any Arabic characters, raising read errors."""
    with open(md_path, "r", encoding="utf-8") as markdown_file:
        while True:
            chunk = markdown_file.read(65536)
            if not chunk:
                break
            for char in chunk:
                code_point = ord(char)
                if (
                    0x0600 <= code_point <= 0x06FF
                    or 0x0750 <= code_point <= 0x077F
                    or 0x08A0 <= code_point <= 0x08FF
                    or 0xFB50 <= code_point <= 0xFDFF
                    or 0xFE70 <= code_point <= 0xFEFF
                ):
                    return True
    return False


def markdown_to_docx(md_path: str, docx_path: str) -> bool:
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

    contains_arabic = has_arabic(md_path)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    reference_doc_path = os.path.join(script_dir, "reference.docx")

    output_filename = os.path.splitext(os.path.basename(docx_path))[0]
    with open(md_path, "r", encoding="utf-8-sig") as markdown_file:
        markdown_text = markdown_file.read()
    page_word = "صفحة" if contains_arabic else "Page"
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        prefix=f".{output_filename}.",
        suffix=".tmp.md",
        dir=output_dir or ".",
        delete=False,
    ) as prepared_file:
        prepared_file.write(scope_page_content(markdown_text, page_word))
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
        "markdown-yaml_metadata_block",
    ]

    if contains_arabic:
        pandoc_command.extend(["-M", "dir=rtl"])
        print("Arabic text detected. Enabled Right-to-Left (RTL) formatting.")

    if os.path.exists(reference_doc_path):
        pandoc_command.extend(["--reference-doc", reference_doc_path])
        print(f"Using reference document for styling: {reference_doc_path}")

    print(f"Executing: {' '.join(pandoc_command)}")
    try:
        completed_process = subprocess.run(
            pandoc_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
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

    args = parser.parse_args()
    try:
        success = markdown_to_docx(args.input_md, args.output_docx)
    except (FileExistsError, OSError, UnicodeDecodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        success = False
    sys.exit(0 if success else 1)
