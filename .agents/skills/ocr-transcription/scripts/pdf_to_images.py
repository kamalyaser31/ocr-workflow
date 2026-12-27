import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image

# Ensure local scripts directory is in sys.path for importing _shared
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pdf_info import describe_extras  # noqa: E402
from _shared import (  # noqa: E402
    write_json_atomic,
    parse_pages,
    make_windows_safe_suffix,
    build_chunk_ranges,
    new_chunk,
)

RENDER_DPI = 200
MAX_LONG_EDGE_PIXELS = 2400
# Smaller pages lose diacritics, even when the image behind the text is small.
MIN_SCAN_EDGE_PIXELS = 1600
FULL_PAGE_IMAGE_COVERAGE = 0.9
IMAGE_EXTENSION = ".jpg"
IMAGE_FORMAT = "JPEG"
JPEG_QUALITY = 92
COLOR_MODE_RGB = "RGB"
COLOR_MODE_GRAYSCALE = "L"


@dataclass(frozen=True)
class ImageRenderRequest:
    input_pdf: Path
    output_dir: Path
    parts_dir: Path
    pages: tuple[int, ...]
    pages_str: str | None = None
    pages_per_file: int = 20
    grayscale: bool = False


def color_mode_for(grayscale: bool) -> str:
    """Return the Pillow image mode for the requested color setting."""
    return COLOR_MODE_GRAYSCALE if grayscale else COLOR_MODE_RGB


def validate_pdf(input_pdf: Path):
    """Open a PDF and return its document handle and page count."""
    if not input_pdf.is_file():
        raise FileNotFoundError(f"PDF file not found: {input_pdf}")
    try:
        document = fitz.open(str(input_pdf))
    except (fitz.EmptyFileError, fitz.FileDataError, RuntimeError) as error:
        raise RuntimeError(f"Unable to open PDF '{input_pdf}': {error}") from error
    if document.is_encrypted:
        document.close()
        raise ValueError(
            f"The PDF file '{input_pdf}' is encrypted or password-protected."
        )
    page_count = len(document)
    if page_count == 0:
        document.close()
        raise ValueError(f"PDF contains no pages: {input_pdf}")
    return document, page_count


def image_name(source_stem: str, page_number: int) -> str:
    """Return a stable, zero-padded output name."""
    return f"{source_stem}_p{page_number:03d}{IMAGE_EXTENSION}"


def valid_existing_image(path: Path, expected_mode: str = COLOR_MODE_RGB) -> bool:
    """Check that an existing output is a readable JPEG in the expected mode."""
    try:
        with Image.open(path) as image:
            matches_contract = (
                image.format == IMAGE_FORMAT and image.mode == expected_mode
            )
            image.verify()
        return matches_contract
    except (OSError, ValueError):
        return False


def full_page_scan_long_edge(page) -> int | None:
    """Return the native long edge of a raster covering most of the page."""
    page_area = page.rect.get_area()
    qualifying_edges = []
    for image in page.get_image_info():
        # The box ignores the rotation of the page, while its rectangle follows it.
        visible_rect = fitz.Rect(image["bbox"]) * page.rotation_matrix & page.rect
        if visible_rect.get_area() / page_area >= FULL_PAGE_IMAGE_COVERAGE:
            qualifying_edges.append(max(image["width"], image["height"]))
    return max(qualifying_edges, default=None)


def render_page(
    document,
    page_number: int,
    output_path: Path,
    grayscale: bool = False,
) -> None:
    """Render one complete 1-based PDF page to the bounded JPEG contract."""
    page = document[page_number - 1]
    longest_page_edge = max(page.rect.width, page.rect.height)
    scan_long_edge = full_page_scan_long_edge(page)
    long_edge_limit = MAX_LONG_EDGE_PIXELS
    if scan_long_edge is not None:
        readable_edge = max(scan_long_edge, MIN_SCAN_EDGE_PIXELS)
        long_edge_limit = min(long_edge_limit, readable_edge)
    zoom = min(RENDER_DPI / 72, long_edge_limit / longest_page_edge)
    rendered_dpi = round(zoom * 72)
    matrix = fitz.Matrix(zoom, zoom)
    colorspace = fitz.csGRAY if grayscale else fitz.csRGB
    mode = color_mode_for(grayscale)
    pix = page.get_pixmap(
        matrix=matrix, colorspace=colorspace, alpha=False, annots=True
    )
    save_kwargs = {
        "format": IMAGE_FORMAT,
        "quality": JPEG_QUALITY,
        "optimize": True,
        "dpi": (rendered_dpi, rendered_dpi),
    }
    if not grayscale:
        save_kwargs["subsampling"] = 0
    with Image.frombytes(mode, (pix.width, pix.height), pix.samples) as image:
        image.save(output_path, **save_kwargs)


def get_page_chunk_dir(
    output_dir: Path, page_number: int, chunk_ranges: list[tuple[int, int]]
) -> tuple[int, Path]:
    """Determine chunk part number and directory for a given page number."""
    for part_number, (start_p, end_p) in enumerate(chunk_ranges, start=1):
        if start_p <= page_number <= end_p:
            return part_number, output_dir / f"chunk_{part_number}"
    raise ValueError(f"Page {page_number} is outside the requested chunk ranges.")


def image_chunk_ranges(request: ImageRenderRequest) -> list[tuple[int, int]]:
    """Return the chunk ranges required by one image request."""
    return build_chunk_ranges(list(request.pages), request.pages_per_file)


def image_chunk_matches(state_chunk: object, expected_chunk: dict) -> bool:
    """Check the durable fields required by downstream OCR stages."""
    if not isinstance(state_chunk, dict):
        return False
    durable_fields = ("part", "filename", "start_page", "end_page")
    status = state_chunk.get("status")
    output_file = state_chunk.get("output_file")
    return (
        all(state_chunk.get(key) == expected_chunk[key] for key in durable_fields)
        and status in {"pending", "completed", "failed"}
        and isinstance(output_file, str)
        and (status != "completed" or bool(output_file))
    )


def load_image_progress(
    progress_file: Path,
    request: ImageRenderRequest,
    total_pages: int,
) -> dict:
    """Load only a state that exactly matches the requested image run."""
    try:
        state = json.loads(progress_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"Existing progress file is unreadable: {progress_file}"
        ) from error
    if not isinstance(state, dict):
        raise RuntimeError(f"Existing progress file is invalid: {progress_file}")
    # Runs started before color_mode was recorded were always RGB.
    state.setdefault("color_mode", COLOR_MODE_RGB)

    expected_state = new_image_progress(request, total_pages)
    invariant_fields = (
        "final_filename",
        "pipeline",
        "dpi",
        "max_long_edge",
        "full_page_image_coverage",
        "image_extension",
        "image_format",
        "jpeg_quality",
        "color_mode",
        "total_pages",
        "total_selected_pages",
        "is_page_selection",
        "is_split",
    )
    try:
        source_matches = (
            Path(state.get("source_file", "")).resolve() == request.input_pdf
        )
    except (OSError, TypeError, ValueError):
        source_matches = False
    state_chunks = state.get("chunks")
    expected_chunks = expected_state["chunks"]
    matches_request = (
        source_matches
        and all(state.get(key) == expected_state[key] for key in invariant_fields)
        and isinstance(state_chunks, list)
        and len(state_chunks) == len(expected_chunks)
        and all(
            image_chunk_matches(state_chunk, expected_chunk)
            for state_chunk, expected_chunk in zip(state_chunks, expected_chunks)
        )
    )
    if not matches_request:
        raise RuntimeError(
            f"Existing progress file belongs to another run: {progress_file}"
        )
    return state


def new_image_progress(request: ImageRenderRequest, total_pages: int) -> dict:
    """Build the initial state for an image rendering run."""
    suffix = make_windows_safe_suffix(list(request.pages)) if request.pages_str else ""
    final_filename = f"{request.input_pdf.stem}{suffix}.md"
    chunks = []
    for part_number, (start_p, end_p) in enumerate(
        image_chunk_ranges(request), start=1
    ):
        first_img = (
            f"chunk_{part_number}/" f"{image_name(request.input_pdf.stem, start_p)}"
        )
        chunks.append(new_chunk(part_number, first_img, start_p, end_p))
    return {
        "source_file": str(request.input_pdf),
        "final_filename": final_filename,
        "pipeline": "images",
        "dpi": RENDER_DPI,
        "max_long_edge": MAX_LONG_EDGE_PIXELS,
        "full_page_image_coverage": FULL_PAGE_IMAGE_COVERAGE,
        "image_extension": IMAGE_EXTENSION,
        "image_format": IMAGE_FORMAT,
        "jpeg_quality": JPEG_QUALITY,
        "color_mode": color_mode_for(request.grayscale),
        "total_pages": total_pages,
        "total_selected_pages": len(request.pages),
        "is_page_selection": bool(request.pages_str),
        "is_split": len(chunks) > 1 or bool(request.pages_str),
        "chunks": chunks,
    }


def create_or_load_progress(
    progress_file: Path,
    request: ImageRenderRequest,
    total_pages: int,
) -> dict:
    """Create image progress or load the exact matching run."""
    if progress_file.exists():
        return load_image_progress(progress_file, request, total_pages)
    progress_data = new_image_progress(request, total_pages)
    write_json_atomic(progress_file, progress_data)
    return progress_data


def prepare_image_workspace(request: ImageRenderRequest) -> None:
    """Create a new image workspace or preserve a tracked resumable run."""
    progress_file = request.parts_dir / "progress.json"
    if not progress_file.exists():
        for directory in (request.parts_dir, request.output_dir):
            if directory.exists() and any(directory.iterdir()):
                raise RuntimeError(
                    f"Output directory '{directory}' is not empty. "
                    "Preserve or resume that run first."
                )
    request.output_dir.mkdir(parents=True, exist_ok=True)
    request.parts_dir.mkdir(parents=True, exist_ok=True)


def validate_render_request(request: ImageRenderRequest) -> None:
    """Reject image requests that cannot produce a bounded run."""
    if not request.pages:
        raise ValueError("Page selection contains no valid pages.")
    if request.pages_per_file < 1:
        raise ValueError("pages_per_file must be at least 1.")


def render_images(request: ImageRenderRequest) -> None:
    """Render all selected pages into JPEGs organized by chunk subdirectories."""
    request = ImageRenderRequest(
        input_pdf=request.input_pdf.resolve(),
        output_dir=request.output_dir.resolve(),
        parts_dir=request.parts_dir.resolve(),
        pages=request.pages,
        pages_str=request.pages_str,
        pages_per_file=request.pages_per_file,
        grayscale=request.grayscale,
    )
    validate_render_request(request)
    prepare_image_workspace(request)
    progress_file = request.parts_dir / "progress.json"
    expected_mode = color_mode_for(request.grayscale)
    document, total_pages = validate_pdf(request.input_pdf)

    try:
        create_or_load_progress(
            progress_file,
            request,
            total_pages,
        )
        chunk_ranges = image_chunk_ranges(request)

        for idx, page_number in enumerate(request.pages, start=1):
            part_number, chunk_dir = get_page_chunk_dir(
                request.output_dir, page_number, chunk_ranges
            )
            chunk_dir.mkdir(parents=True, exist_ok=True)

            expected_name = image_name(request.input_pdf.stem, page_number)
            output_path = (chunk_dir / expected_name).resolve()

            if valid_existing_image(output_path, expected_mode):
                continue
            if output_path.exists():
                output_path.unlink()
            render_page(document, page_number, output_path, grayscale=request.grayscale)
            if not valid_existing_image(output_path, expected_mode):
                raise RuntimeError(f"Rendered image failed validation: {output_path}")
            print(f"[{idx}/{len(request.pages)}] Created: {output_path}")
    finally:
        document.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Render complete PDF pages as bounded JPEG images "
            "(RGB by default, or optional grayscale)."
        )
    )
    parser.add_argument("input_pdf", type=Path, help="Source PDF path.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output_images"),
        help="Output directory for images.",
    )
    parser.add_argument(
        "--parts-dir",
        type=Path,
        default=Path("output_parts"),
        help="Output directory for progress tracking (default: output_parts).",
    )
    parser.add_argument(
        "--pages",
        help="1-based pages, for example: 1-3,8. Defaults to all pages.",
    )
    parser.add_argument(
        "--pages_per_file",
        type=int,
        default=20,
        help="Pages per chunk (default: 20).",
    )
    parser.add_argument(
        "--grayscale",
        action="store_true",
        help="Render pages as single-channel grayscale JPEGs instead of RGB.",
    )
    parser.add_argument(
        "--info-only",
        "--info_only",
        dest="info_only",
        action="store_true",
        help="Print the page count, links and bookmarks, then exit.",
    )
    args = parser.parse_args()

    try:
        resolved_pdf = args.input_pdf.resolve()
        resolved_dir = args.output_dir.resolve()
        parts_dir = args.parts_dir.resolve()

        document, total_pages = validate_pdf(resolved_pdf)
        with document:
            pages = parse_pages(args.pages, total_pages)
            if args.info_only:
                # Damaged links or outlines would flood the report with warnings.
                fitz.TOOLS.mupdf_display_errors(False)
                print(f"Total pages: {total_pages}")
                print(f"Selected pages: {len(pages)}")
                for line in describe_extras(document, pages):
                    print(line)
                return 0

        if not pages:
            raise ValueError("Page selection contains no valid pages.")

        if args.pages_per_file < 1:
            raise ValueError("pages_per_file must be at least 1.")

        render_request = ImageRenderRequest(
            input_pdf=resolved_pdf,
            output_dir=resolved_dir,
            parts_dir=parts_dir,
            pages=tuple(pages),
            pages_str=args.pages,
            pages_per_file=args.pages_per_file,
            grayscale=args.grayscale,
        )
        render_images(render_request)
        print(f"Completed: {len(pages)} image(s) in {resolved_dir}")
        print(f"Workflow tracking file initialized at: {parts_dir / 'progress.json'}")
        return 0
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # Link texts and titles hold characters the Windows console cannot encode.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
