import json
import os
import argparse
import sys
from pathlib import Path, PureWindowsPath

# Ensure local scripts directory is in sys.path for importing _shared
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _shared import (  # noqa: E402
    QURAN_REPORT_FILENAME,
    SAMPLE_FILENAME,
    SAMPLE_TEXT_FILENAME,
    write_json_atomic,
    write_text_atomic,
)
from _quality import (  # noqa: E402
    build_report,
    find_mixed_headings,
    needs_source_review,
    split_pages,
)

SUPPORTED_IMAGE_EXTENSIONS = {".jpg", ".png"}
# Written by the agent once the user approves the decisions for this book.
BOOK_DECISIONS_FILENAME = "book_decisions.md"


def resolve_workspace_file(directory: Path, filename: str) -> Path:
    """Resolve a plain filename while keeping it inside its workspace."""
    windows_name = PureWindowsPath(filename)
    if not filename or Path(filename).name != filename:
        raise ValueError(f"Unsafe workspace filename: {filename!r}")
    if windows_name.name != filename or windows_name.is_absolute():
        raise ValueError(f"Unsafe workspace filename: {filename!r}")
    resolved_path = (directory / filename).resolve()
    if resolved_path.parent != directory.resolve():
        raise ValueError(f"Workspace path escapes its directory: {filename!r}")
    return resolved_path


def resolve_final_output(project_root: Path, filename: str) -> Path:
    """Confine the final Markdown file to the project's md directory."""
    if Path(filename).suffix.lower() != ".md":
        raise ValueError("The final output name must end with .md.")
    output_dir = (project_root / "md").resolve()
    output_path = resolve_workspace_file(output_dir, filename)
    if output_path.exists():
        raise FileExistsError(
            f"Final output already exists and will not be overwritten: "
            f"{output_path}"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_path


def collect_part_paths(chunks: list, output_parts_dir: Path) -> list:
    """Validate every tracked chunk before any merged file is created."""
    incomplete_parts = [
        chunk["part"] for chunk in chunks if chunk["status"] != "completed"
    ]
    if incomplete_parts:
        raise ValueError(f"Incomplete parts cannot be merged: {incomplete_parts}")

    part_paths = []
    for chunk in chunks:
        output_filename = chunk.get("output_file")
        if not output_filename:
            raise ValueError(f"Chunk {chunk['part']} has no validated output file.")
        part_path = resolve_workspace_file(output_parts_dir, output_filename)
        if not part_path.is_file():
            raise FileNotFoundError(
                f"Validated file for chunk {chunk['part']} is missing: " f"{part_path}"
            )
        part_paths.append(part_path)
    return part_paths


def merge_part_files(part_paths: list, merged_path: Path) -> None:
    """Create one durable Markdown file from validated part files."""
    merged_content = []
    for part_path in part_paths:
        merged_content.append(part_path.read_text(encoding="utf-8").rstrip())
        print(f"Merged: {part_path.name}")
    write_text_atomic(merged_path, "\n\n".join(merged_content) + "\n")


def tracked_image_extension(progress_data: dict) -> str:
    """Return the current extension or the legacy PNG extension."""
    image_extension = progress_data.get("image_extension", ".png")
    if image_extension not in SUPPORTED_IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported tracked image extension: {image_extension!r}")
    return image_extension


def cleanup_completed_run(
    progress_path: Path,
    progress_data: dict,
    part_paths: list,
) -> None:
    """Remove only verified intermediates belonging to the completed run."""
    output_parts_dir = progress_path.parent
    project_root = output_parts_dir.parent
    for part_path in part_paths:
        part_path.unlink()
        print(f"Deleted Markdown part: {part_path.name}")

    pipeline = progress_data.get("pipeline", "pdf")

    if pipeline == "images":
        images_dir = (project_root / "output_images").resolve()
        source_stem = Path(progress_data.get("source_file", "")).stem
        image_extension = tracked_image_extension(progress_data)
        if images_dir.is_dir():
            for chunk in progress_data.get("chunks", []):
                part_num = chunk.get("part", 1)
                chunk_dir = images_dir / f"chunk_{part_num}"
                start_page = chunk.get("start_page", 1)
                end_page = chunk.get("end_page", start_page)

                for page_num in range(start_page, end_page + 1):
                    img_name = f"{source_stem}_p{page_num:03d}{image_extension}"
                    img_path = chunk_dir / img_name
                    if img_path.is_file():
                        img_path.unlink()
                        print(f"Deleted image: chunk_{part_num}/{img_name}")
                    else:
                        img_path_direct = images_dir / img_name
                        if img_path_direct.is_file():
                            img_path_direct.unlink()
                            print(f"Deleted image: {img_name}")

                if chunk_dir.is_dir():
                    try:
                        chunk_dir.rmdir()
                        print(f"Removed chunk directory: chunk_{part_num}")
                    except OSError:
                        pass
            try:
                images_dir.rmdir()
                print("Removed directory: output_images")
            except OSError:
                pass
    else:
        for chunk in progress_data.get("chunks", []):
            filename = chunk.get("filename")
            if filename:
                try:
                    pdf_path = resolve_workspace_file(output_parts_dir, filename)
                    source_name = os.path.basename(progress_data.get("source_file", ""))
                    if pdf_path.is_file() and pdf_path.name != source_name:
                        pdf_path.unlink()
                        print(f"Deleted PDF chunk: {pdf_path.name}")
                except (ValueError, OSError) as error:
                    print(
                        f"Warning: Failed to clean up PDF chunk {filename}: "
                        f"{error}",
                        file=sys.stderr,
                    )

    (output_parts_dir / BOOK_DECISIONS_FILENAME).unlink(missing_ok=True)
    (output_parts_dir / QURAN_REPORT_FILENAME).unlink(missing_ok=True)
    (output_parts_dir / SAMPLE_FILENAME).unlink(missing_ok=True)
    (output_parts_dir / SAMPLE_TEXT_FILENAME).unlink(missing_ok=True)
    progress_path.unlink()


def load_merge_state(progress_file: Path) -> dict:
    """Load a nonempty merge state."""
    progress_data = json.loads(progress_file.read_text(encoding="utf-8"))
    if not progress_data.get("chunks"):
        raise ValueError("No chunks found in progress.json.")
    return progress_data


def clean_merged_run(progress_file: Path) -> None:
    """Remove intermediates that a completed merge kept for review."""
    progress_data = load_merge_state(progress_file)
    # Only a finished merge records this name, so an unrelated file that
    # blocked the merge can never pass for its result.
    merged_name = progress_data.get("merged_file")
    if not merged_name:
        raise ValueError("Nothing was cleaned: this run has not been merged.")
    part_paths = collect_part_paths(progress_data["chunks"], progress_file.parent)
    output_dir = (progress_file.parent.parent / "md").resolve()
    final_path = resolve_workspace_file(output_dir, merged_name)
    if not final_path.is_file():
        raise FileNotFoundError(
            f"Nothing was cleaned: the merged file is missing: {final_path}"
        )
    cleanup_completed_run(progress_file, progress_data, part_paths)


def print_book_decisions(output_parts_dir: Path) -> None:
    """Show the approved decisions, which cleanup is about to delete."""
    decisions_path = output_parts_dir / BOOK_DECISIONS_FILENAME
    if decisions_path.is_file():
        # The merge is already done, so a bad byte must not fail the run.
        decisions = decisions_path.read_text(encoding="utf-8-sig", errors="replace")
        print(f"Book decisions, for unifying the headings above:\n{decisions}\n")


def execute_merge(progress_file: Path, output_name_override=None) -> bool:
    """Merge validated parts, then clean up unless pages need review."""
    progress_data = load_merge_state(progress_file)
    chunks = progress_data["chunks"]
    part_paths = collect_part_paths(chunks, progress_file.parent)
    final_name = output_name_override or progress_data.get(
        "final_filename", "final_full_ocr_output.md"
    )
    project_root = progress_file.parent.parent
    final_path = resolve_final_output(project_root, final_name)
    merge_part_files(part_paths, final_path)
    print("\nQuality report:")
    merged_text = final_path.read_text(encoding="utf-8")
    print("\n".join(build_report(merged_text)))
    print()
    if needs_source_review(merged_text):
        progress_data["merged_file"] = final_path.name
        write_json_atomic(progress_file, progress_data)
        print(
            "Intermediate files were kept: check the pages listed above against "
            "their source, fix the merged file, then rerun with --clean."
        )
    else:
        if find_mixed_headings(split_pages(merged_text)):
            print_book_decisions(progress_file.parent)
        cleanup_completed_run(
            progress_file,
            progress_data,
            part_paths,
        )
    print(f"Final merged file written to: '{final_path}'")
    return True


def merge_parts(progress_path, final_output_name_override=None, clean_only=False):
    """Merge a complete tracked run, or only clean one kept for review."""
    progress_file = Path(progress_path).resolve()
    if not progress_file.is_file():
        print(f"Error: {progress_file} not found.", file=sys.stderr)
        return False
    try:
        if clean_only:
            clean_merged_run(progress_file)
            return True
        return execute_merge(progress_file, final_output_name_override)
    except (
        FileExistsError,
        FileNotFoundError,
        json.JSONDecodeError,
        KeyError,
        OSError,
        UnicodeDecodeError,
        ValueError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return False


if __name__ == "__main__":
    # Force UTF-8 for stdout to prevent Windows encoding errors
    if sys.stdout.encoding != "utf-8":
        import io

        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Merge completed OCR parts into one Markdown file."
    )
    parser.add_argument(
        "--progress",
        default=os.path.join("output_parts", "progress.json"),
        help="Tracker path (default: output_parts/progress.json).",
    )
    parser.add_argument(
        "--output-name",
        default=None,
        help="Optional final Markdown filename override.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Only remove intermediates kept for review after a merge.",
    )
    args = parser.parse_args()

    success = merge_parts(args.progress, args.output_name, args.clean)
    sys.exit(0 if success is not False else 1)
