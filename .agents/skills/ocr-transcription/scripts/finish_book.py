"""Validate, verify verses, merge and convert the book in one command."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
# Ensure local scripts directory is in sys.path for importing local modules
sys.path.insert(0, str(SCRIPTS_DIR))
from _quality import find_mixed_headings, split_pages  # noqa: E402

# Apart from 1, so that a pause for review never passes for a failed script.
NEEDS_REVIEW_EXIT_CODE = 3


class StepFailed(RuntimeError):
    """A step reported its own error, so the remaining ones must not run."""


def run_step(script_name: str, *arguments: str) -> None:
    """Run one script of the skill, sharing this console."""
    print(f"\n=== {script_name} ===", flush=True)
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *arguments],
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    if result.returncode:
        raise StepFailed(f"Stopped: {script_name} failed. No later step was run.")


def review_reason(progress_path: Path, merged_path: Path) -> str | None:
    """Tell why the merged text must be corrected before it goes to Word."""
    # A merge that needs no check against the source removes its tracker.
    if progress_path.exists():
        return "check the listed pages, fix the merged file, run merge_parts.py --clean"
    if find_mixed_headings(split_pages(merged_path.read_text(encoding="utf-8"))):
        return "unify the listed headings in the merged file"
    return None


def finish_book(args: argparse.Namespace) -> int:
    """Run every step after the transcription, stopping where one needs care."""
    progress_path = Path("output_parts") / "progress.json"
    progress_data = json.loads(progress_path.read_text(encoding="utf-8"))
    merged_name = args.output_name or progress_data["final_filename"]
    merged_path = Path("md") / merged_name
    layout = ["--dir", args.dir, "--lang", args.lang]
    # Each converter with its output and its own options.
    conversions = [
        ("convert_to_docx.py", Path("word") / f"{merged_path.stem}.docx", layout)
    ]
    if args.epub:
        conversions.append(
            (
                "convert_to_epub.py",
                Path("epub") / f"{merged_path.stem}.epub",
                ["--title", args.epub, *layout],
            )
        )
    output_paths = [merged_path, *(path for _, path, _ in conversions)]
    for output_path in output_paths:
        if output_path.exists():
            raise FileExistsError(
                f"{output_path} already exists. Choose another --output-name."
            )

    run_step("validate_chunk.py", "--all")
    applies = ["--apply"] if args.riwayah == "hafs" else []
    run_step("verify_quran.py", "--riwayah", args.riwayah, *applies)
    run_step("merge_parts.py", "--output-name", merged_name)

    reason = review_reason(progress_path, merged_path)
    if reason:
        print(f"\nPaused before Word: {reason}, then run:")
        for script_name, output_path, options in conversions:
            paths = f'"{merged_path.as_posix()}" "{output_path.as_posix()}"'
            print(script_name, paths, subprocess.list2cmdline(options))
        return NEEDS_REVIEW_EXIT_CODE
    for script_name, output_path, options in conversions:
        run_step(script_name, str(merged_path), str(output_path), *options)
    print("\nFinished:", *(path.as_posix() for path in output_paths), sep="\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--riwayah",
        choices=("hafs", "other"),
        default="hafs",
        help="With 'hafs' (default), verses are corrected; with 'other', only "
        "reported.",
    )
    parser.add_argument("--output-name", help="Final Markdown filename override.")
    parser.add_argument(
        "--epub", metavar="TITLE", help="Also make an EPUB with this book title."
    )
    parser.add_argument(
        "--dir",
        choices=("auto", "ltr", "rtl"),
        default="auto",
        help="Direction of the outputs (default: auto).",
    )
    parser.add_argument(
        "--lang",
        default="en-US",
        help="Language of the Latin-script text, e.g. de-DE (default: en-US).",
    )
    try:
        return finish_book(parser.parse_args())
    except (KeyError, OSError, StepFailed, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # A redirected Windows console may not encode Arabic paths.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
