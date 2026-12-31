import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

from PIL import Image
from pypdf import PdfReader, PdfWriter

PROJECT_ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = PROJECT_ROOT / ".agents" / "skills" / "ocr-transcription" / "scripts"


def load_script(module_name: str, filename: str):
    module_path = SCRIPTS_DIR / filename
    module_spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


split_pdf_module = load_script("split_pdf_module", "splitt_pdf.py")
validate_chunk_module = load_script("validate_chunk_module", "validate_chunk.py")
merge_parts_module = load_script("merge_parts_module", "merge_parts.py")
quality_module = load_script("quality_module", "_quality.py")
pdf_to_images_module = load_script("pdf_to_images_module", "pdf_to_images.py")
convert_to_docx_module = load_script("convert_to_docx_module", "convert_to_docx.py")
convert_to_epub_module = load_script("convert_to_epub_module", "convert_to_epub.py")
quran_module = load_script("quran_module", "_quran.py")
quran_quotes_module = load_script("quran_quotes_module", "_quran_quotes.py")
verify_quran_module = load_script("verify_quran_module", "verify_quran.py")
quran_font_module = load_script("quran_font_module", "_quran_font.py")
QURAN = quran_module.Quran()


def assert_raises(expected_exception, operation):
    try:
        operation()
    except expected_exception:
        return
    raise AssertionError(f"Expected {expected_exception.__name__} to be raised.")


def create_pdf(
    pdf_path: Path, page_count: int, width: int = 72, height: int = 72
) -> None:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=width, height=height)
    with pdf_path.open("wb") as pdf_file:
        writer.write(pdf_file)


def write_progress(progress_path: Path, chunks: list, **overrides) -> None:
    progress = {
        "final_filename": "book.md",
        "is_page_selection": False,
        "is_split": len(chunks) > 1,
        "chunks": chunks,
    }
    progress.update(overrides)
    progress_path.write_text(json.dumps(progress, ensure_ascii=False), encoding="utf-8")


def completed_chunk(part: int, page: int) -> dict:
    return {
        "part": part,
        "filename": f"book_part_{part}.pdf",
        "start_page": page,
        "end_page": page,
        "status": "completed",
        "output_file": f"part_{part}_output.md",
    }


def in_temporary_project(test_operation) -> None:
    previous_directory = Path.cwd()
    with tempfile.TemporaryDirectory() as temp_directory:
        project_dir = Path(temp_directory)
        os.chdir(project_dir)
        try:
            test_operation(project_dir)
        finally:
            os.chdir(previous_directory)


def run_script(script_name: str, arguments: list[str], cwd: Path):
    """Run one project CLI from the requested workspace."""
    command = [
        sys.executable,
        "-B",
        str(SCRIPTS_DIR / script_name),
        *arguments,
    ]
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def image_render_request(
    project_dir: Path,
    pdf_path: Path,
    pages: list[int],
    *,
    pages_str: str | None = None,
    pages_per_file: int = 20,
    grayscale: bool = False,
):
    """Build a real image-render request for a temporary project."""
    return pdf_to_images_module.ImageRenderRequest(
        input_pdf=pdf_path,
        output_dir=project_dir / "output_images",
        parts_dir=project_dir / "output_parts",
        pages=tuple(pages),
        pages_str=pages_str,
        pages_per_file=pages_per_file,
        grayscale=grayscale,
    )


def test_page_ranges_keep_only_document_intersection() -> None:
    cases = {
        "200-300": [],
        "175-200": [175, 176, 177],
        "0-3": [1, 2, 3],
        "5,8,10-12": [5, 8, 10, 11, 12],
    }
    for page_expression, expected_pages in cases.items():
        actual_pages = split_pdf_module.parse_pages(page_expression, 177)
        assert actual_pages == expected_pages


def test_invalid_selection_creates_no_workspace() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        output_dir = project_dir / "output_parts"
        create_pdf(pdf_path, 2)
        assert_raises(
            ValueError,
            lambda: split_pdf_module.split_pdf(str(pdf_path), str(output_dir), "bad"),
        )
        assert not output_dir.exists()

    in_temporary_project(scenario)


def test_split_preserves_every_nonempty_workspace() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 2)
        preserved_files = {
            "orphan": ("part_1_temp.md", "earlier run"),
            "corrupt": ("progress.json", "{not-json"),
            "completed": (
                "progress.json",
                json.dumps(
                    {
                        "chunks": [
                            {
                                "part": 1,
                                "status": "completed",
                            }
                        ]
                    }
                ),
            ),
        }
        for case_name, (filename, content) in preserved_files.items():
            output_dir = project_dir / case_name / "output_parts"
            output_dir.mkdir(parents=True)
            sentinel_path = output_dir / filename
            sentinel_path.write_text(content, encoding="utf-8")
            assert_raises(
                RuntimeError,
                lambda output_dir=output_dir: split_pdf_module.split_pdf(
                    str(pdf_path), str(output_dir)
                ),
            )
            assert sentinel_path.read_text(encoding="utf-8") == content

    in_temporary_project(scenario)


def test_split_writes_canonical_selected_page_state() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        output_dir = project_dir / "output_parts"
        create_pdf(pdf_path, 12)
        split_pdf_module.split_pdf(str(pdf_path), str(output_dir), "5,8,10-12")
        progress = json.loads(
            (output_dir / "progress.json").read_text(encoding="utf-8")
        )
        assert progress["final_filename"] == "book_p5_8_10-12.md"
        assert progress["total_selected_pages"] == 5
        assert [chunk["start_page"] for chunk in progress["chunks"]] == [
            5,
            8,
            10,
        ]

    in_temporary_project(scenario)


def test_external_pdf_split_outputs_stay_in_cwd() -> None:
    def scenario(project_dir: Path) -> None:
        source_dir = project_dir / "external_source"
        workspace_dir = project_dir / "workspace"
        source_dir.mkdir()
        workspace_dir.mkdir()
        pdf_path = source_dir / "book.pdf"
        create_pdf(pdf_path, 2)

        completed_process = run_script(
            "splitt_pdf.py",
            [str(pdf_path), "--pages", "1-2"],
            workspace_dir,
        )

        assert completed_process.returncode == 0, completed_process.stderr
        assert (workspace_dir / "output_parts" / "progress.json").is_file()
        assert list((workspace_dir / "output_parts").glob("book_part_*.pdf"))
        assert not (source_dir / "output_parts").exists()

    in_temporary_project(scenario)


def test_pdf_to_images_renders_fixed_jpegs_and_resumes() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 3)
        request = image_render_request(project_dir, pdf_path, [1, 2, 3])
        pdf_to_images_module.render_images(request)
        image_paths = sorted(request.output_dir.glob("chunk_*/*.jpg"))
        assert len(image_paths) == 3
        for image_path in image_paths:
            with Image.open(image_path) as image:
                assert image.format == "JPEG"
                assert image.mode == "RGB"
                assert image.size == (200, 200)
        first_bytes = [path.read_bytes() for path in image_paths]
        progress = json.loads(
            (request.parts_dir / "progress.json").read_text(encoding="utf-8")
        )
        assert progress["pipeline"] == "images"
        assert progress["dpi"] == 200
        assert progress["max_long_edge"] == 2400
        assert progress["full_page_image_coverage"] == 0.9
        assert progress["image_extension"] == ".jpg"
        assert progress["image_format"] == "JPEG"
        assert progress["jpeg_quality"] == 92
        assert progress["color_mode"] == "RGB"
        assert "project_root" not in progress
        assert progress["total_selected_pages"] == 3
        pdf_to_images_module.render_images(request)
        assert [path.read_bytes() for path in image_paths] == first_bytes

    in_temporary_project(scenario)


def test_pdf_to_images_caps_long_edge_without_changing_aspect_ratio() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "wide.pdf"
        create_pdf(pdf_path, 1, width=1440, height=720)
        request = image_render_request(project_dir, pdf_path, [1])

        pdf_to_images_module.render_images(request)

        image_path = next(request.output_dir.glob("chunk_*/*.jpg"))
        with Image.open(image_path) as image:
            assert image.size == (2400, 1200)

    in_temporary_project(scenario)


def test_full_page_image_sets_a_readable_page_size() -> None:
    def scenario(project_dir: Path) -> None:
        # A small background must not shrink the page printed over it.
        for image_edge, expected_edge in ((100, 1600), (1800, 1800), (3000, 2400)):
            image_bytes = BytesIO()
            Image.new("RGB", (image_edge, image_edge), "white").save(
                image_bytes, format="JPEG"
            )
            output_path = project_dir / f"{image_edge}.jpg"
            with pdf_to_images_module.fitz.open() as document:
                page = document.new_page(width=900, height=900)
                page.insert_image(page.rect, stream=image_bytes.getvalue())
                pdf_to_images_module.render_page(document, 1, output_path)
            with Image.open(output_path) as image:
                assert max(image.size) == expected_edge

    in_temporary_project(scenario)


def test_info_only_lists_authored_links_and_bookmarks() -> None:
    def scenario(project_dir: Path) -> None:
        fitz = pdf_to_images_module.fitz

        def info(name: str, bookmarks: list, *options: str) -> str:
            with fitz.open() as document:
                for page_number in range(1, 11):
                    page = document.new_page()
                    page.insert_text((50, 100), "Tanzil site")
                    advert = {"kind": fitz.LINK_URI, "uri": "http://advert.example"}
                    page.insert_link({**advert, "from": fitz.Rect(0, 0, 9, 9)})
                    if page_number == 2:
                        area = fitz.Rect(45, 85, 130, 105)
                        page.insert_link(
                            {**advert, "uri": "https://tanzil.net", "from": area}
                        )
                document.set_toc(bookmarks)
                document.save(project_dir / name)
            process = run_script(
                "pdf_to_images.py", [name, "--info-only", *options], project_dir
            )
            assert process.returncode == 0, process.stderr
            assert not (project_dir / "output_parts").exists()
            return process.stdout

        chapters = [[1, "باب الصلاة", 1], [2, "شروطها", 2], [1, "باب الزكاة", 9]]
        report = info("book.pdf", chapters)
        assert "2 | Tanzil site | https://tanzil.net" in report
        assert "advert.example" not in report
        assert "2 | 2 | شروطها" in report

        slides = [[1, f"Slide {number}", number] for number in range(1, 11)]
        assert "Bookmarks" not in info("slides.pdf", slides)
        assert "Links" not in info("part.pdf", chapters, "--pages", "5-6")

    in_temporary_project(scenario)


def test_full_page_scan_prevents_upscale_and_preserves_overlay() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "scan.pdf"
        scan_bytes = BytesIO()
        Image.new("RGB", (1700, 1700), "white").save(scan_bytes, format="JPEG")
        with pdf_to_images_module.fitz.open() as document:
            page = document.new_page(width=1000, height=1000)
            page.insert_image(page.rect, stream=scan_bytes.getvalue())
            page.draw_rect(
                pdf_to_images_module.fitz.Rect(0, 0, 80, 80),
                color=(0, 0, 0),
                fill=(0, 0, 0),
                overlay=True,
            )
            document.save(pdf_path)
        request = image_render_request(project_dir, pdf_path, [1])

        pdf_to_images_module.render_images(request)

        image_path = next(request.output_dir.glob("chunk_*/*.jpg"))
        with Image.open(image_path) as image:
            assert image.size == (1700, 1700)
            assert sum(image.getpixel((5, 5))) < 100

    in_temporary_project(scenario)


def test_sideways_full_page_scan_is_not_enlarged() -> None:
    fitz = pdf_to_images_module.fitz
    scan_bytes = BytesIO()
    Image.new("RGB", (1205, 1700), "white").save(scan_bytes, format="JPEG")
    with fitz.open() as document:
        page = document.new_page(width=482, height=680)
        page.insert_image(page.rect, stream=scan_bytes.getvalue())
        page.set_rotation(90)
        with fitz.open("pdf", document.tobytes()) as saved:
            assert pdf_to_images_module.full_page_scan_long_edge(saved[0]) == 1700


def test_external_pdf_image_outputs_stay_in_cwd() -> None:
    def scenario(project_dir: Path) -> None:
        source_dir = project_dir / "external_source"
        workspace_dir = project_dir / "workspace"
        source_dir.mkdir()
        workspace_dir.mkdir()
        pdf_path = source_dir / "book.pdf"
        create_pdf(pdf_path, 2)

        completed_process = run_script(
            "pdf_to_images.py",
            [str(pdf_path)],
            workspace_dir,
        )

        assert completed_process.returncode == 0, completed_process.stderr
        assert (workspace_dir / "output_parts" / "progress.json").is_file()
        assert len(list((workspace_dir / "output_images").glob("chunk_*/*.jpg"))) == 2
        assert not (source_dir / "output_parts").exists()
        assert not (source_dir / "output_images").exists()

    in_temporary_project(scenario)


def test_validation_commits_state_before_removing_raw_file() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        temp_path = output_dir / "part_1_temp.md"
        chunk = completed_chunk(1, 1)
        chunk["status"] = "pending"
        chunk["output_file"] = ""
        write_progress(progress_path, [chunk])
        temp_path.write_text("--- Page 1 ---\nUnique text", encoding="utf-8")

        counts = validate_chunk_module.run_validation(
            [1], str(progress_path), str(output_dir)
        )
        saved_progress = json.loads(progress_path.read_text(encoding="utf-8"))
        assert counts == (1, 0, 0)
        assert saved_progress["chunks"][0]["status"] == "completed"
        assert (output_dir / "part_1_output.md").is_file()
        assert not temp_path.exists()

    in_temporary_project(scenario)


def test_validation_cli_missing_progress_exits_with_failure() -> None:
    command = [
        sys.executable,
        "-B",
        str(SCRIPTS_DIR / "validate_chunk.py"),
        "1",
        "--progress",
        "missing-progress.json",
    ]
    completed_process = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed_process.returncode != 0


def test_merge_aborts_when_validated_part_is_missing() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        write_progress(progress_path, [completed_chunk(1, 1)])
        assert merge_parts_module.merge_parts(str(progress_path)) is False
        assert progress_path.exists()
        assert not (project_dir / "md" / "book.md").exists()

    in_temporary_project(scenario)


def test_merge_rejects_output_path_escape() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        chunk = completed_chunk(1, 1)
        write_progress(progress_path, [chunk])
        (output_dir / chunk["output_file"]).write_text(
            "--- Page 1 ---\nUnique text", encoding="utf-8"
        )
        outside_path = project_dir / "outside.md"
        outside_path.write_text("preserve me", encoding="utf-8")
        assert (
            merge_parts_module.merge_parts(str(progress_path), "..\\outside.md")
            is False
        )
        assert outside_path.read_text(encoding="utf-8") == "preserve me"

    in_temporary_project(scenario)


def test_merge_ignores_untrusted_project_root() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "workspace" / "output_parts"
        output_dir.mkdir(parents=True)
        progress_path = output_dir / "progress.json"
        outside_root = project_dir / "outside"
        chunk = completed_chunk(1, 1)
        write_progress(
            progress_path,
            [chunk],
            project_root=str(outside_root),
        )
        (output_dir / chunk["output_file"]).write_text(
            "--- Page 1 ---\nUnique text",
            encoding="utf-8",
        )

        assert merge_parts_module.merge_parts(str(progress_path)) is True
        assert (project_dir / "workspace" / "md" / "book.md").is_file()
        assert not (outside_root / "md" / "book.md").exists()

    in_temporary_project(scenario)


def test_image_merge_removes_tracked_jpegs() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        image_dir = project_dir / "output_images" / "chunk_1"
        output_dir.mkdir()
        image_dir.mkdir(parents=True)
        progress_path = output_dir / "progress.json"
        chunk = completed_chunk(1, 1)
        write_progress(
            progress_path,
            [chunk],
            pipeline="images",
            source_file=str(project_dir / "book.pdf"),
            image_extension=".jpg",
        )
        (output_dir / chunk["output_file"]).write_text(
            "--- Page 1 ---\nUnique text", encoding="utf-8"
        )
        image_path = image_dir / "book_p001.jpg"
        image_path.write_bytes(b"rendered image")

        assert merge_parts_module.merge_parts(str(progress_path)) is True
        assert not image_path.exists()
        assert not (project_dir / "output_images").exists()

    in_temporary_project(scenario)


def test_merge_preserves_existing_final_output() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        chunk = completed_chunk(1, 1)
        write_progress(progress_path, [chunk])
        (output_dir / chunk["output_file"]).write_text(
            "--- Page 1 ---\nNew text", encoding="utf-8"
        )
        final_path = project_dir / "md" / "book.md"
        final_path.parent.mkdir()
        final_path.write_text("existing text", encoding="utf-8")
        assert merge_parts_module.merge_parts(str(progress_path)) is False
        assert final_path.read_text(encoding="utf-8") == "existing text"
        assert progress_path.exists()

    in_temporary_project(scenario)


def test_merge_allows_identical_page_contents() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        chunks = [completed_chunk(1, 1), completed_chunk(2, 2)]
        write_progress(progress_path, chunks)
        for chunk in chunks:
            page_number = chunk["start_page"]
            (output_dir / chunk["output_file"]).write_text(
                f"--- Page {page_number} ---\nRepeated",
                encoding="utf-8",
            )
        assert merge_parts_module.merge_parts(str(progress_path)) is True
        final_path = project_dir / "md" / "book.md"
        assert final_path.is_file()
        assert final_path.read_text(encoding="utf-8").count("Repeated") == 2
        assert not progress_path.exists()

    in_temporary_project(scenario)


def test_convert_to_docx_conversion() -> None:
    def scenario(project_dir: Path) -> None:
        md_path = project_dir / "input.md"
        docx_path = project_dir / "output.docx"
        md_path.write_text(
            "---\ntitle: Literal source line\n---\nBody text.",
            encoding="utf-8",
        )

        pandoc_bin = convert_to_docx_module.find_pandoc()
        if pandoc_bin is None:
            success = convert_to_docx_module.markdown_to_docx(
                str(md_path), str(docx_path)
            )
            assert success is False
            assert not docx_path.exists()
        else:
            success = convert_to_docx_module.markdown_to_docx(
                str(md_path), str(docx_path)
            )
            assert success is True
            assert docx_path.is_file()
            with zipfile.ZipFile(docx_path) as docx_archive:
                document_xml = docx_archive.read("word/document.xml").decode("utf-8")
            assert "title: Literal source line" in document_xml

    in_temporary_project(scenario)


def test_convert_to_docx_raises_on_overwrite() -> None:
    def scenario(project_dir: Path) -> None:
        md_path = project_dir / "input.md"
        docx_path = project_dir / "output.docx"
        md_path.write_text("Some markdown content.", encoding="utf-8")
        docx_path.write_text("Existing word file.", encoding="utf-8")

        assert_raises(
            FileExistsError,
            lambda: convert_to_docx_module.markdown_to_docx(
                str(md_path), str(docx_path)
            ),
        )

    in_temporary_project(scenario)


def test_pdf_to_images_preserves_invalid_progress() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 1)
        invalid_states = {
            "corrupt": "{not-json",
            "conflicting": json.dumps(
                {
                    "source_file": str(pdf_path.resolve()),
                    "pipeline": "images",
                    "dpi": 144,
                    "total_selected_pages": 1,
                    "chunks": [
                        {
                            "part": 1,
                            "start_page": 1,
                            "end_page": 1,
                        }
                    ],
                }
            ),
        }
        for case_name, state_text in invalid_states.items():
            case_dir = project_dir / case_name
            parts_dir = case_dir / "output_parts"
            parts_dir.mkdir(parents=True)
            progress_path = parts_dir / "progress.json"
            progress_path.write_text(state_text, encoding="utf-8")
            request = pdf_to_images_module.ImageRenderRequest(
                input_pdf=pdf_path,
                output_dir=case_dir / "output_images",
                parts_dir=parts_dir,
                pages=(1,),
            )
            assert_raises(
                RuntimeError,
                lambda request=request: pdf_to_images_module.render_images(request),
            )
            assert progress_path.read_text(encoding="utf-8") == state_text

    in_temporary_project(scenario)


def test_custom_page_range_single_chunk_cleanup() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        output_dir = project_dir / "output_parts"
        create_pdf(pdf_path, 10)

        split_pdf_module.split_pdf(
            str(pdf_path), str(output_dir), "1-2", pages_per_file=20
        )
        progress_path = output_dir / "progress.json"

        assert progress_path.is_file()
        progress_data = json.loads(progress_path.read_text(encoding="utf-8"))

        assert progress_data["is_split"] is True
        assert len(progress_data["chunks"]) == 1

        part_1_temp = output_dir / "part_1_temp.md"
        part_1_temp.write_text(
            "--- Page 1 ---\nContent 1\n--- Page 2 ---\nContent 2", encoding="utf-8"
        )

        passed, failed, skipped = validate_chunk_module.run_validation(
            [1], str(progress_path), str(output_dir)
        )
        assert passed == 1 and failed == 0 and skipped == 0

        assert merge_parts_module.merge_parts(str(progress_path)) is True

        assert not progress_path.exists()
        assert not list(output_dir.glob("book_part_*.pdf"))
        assert not list(output_dir.glob("part_*_output.md"))

    in_temporary_project(scenario)


def test_validation_resume_all_completed_chunks() -> None:
    def scenario(project_dir: Path) -> None:
        progress_path = project_dir / "output_parts" / "progress.json"
        progress_path.parent.mkdir(exist_ok=True)

        chunks = [
            {
                "part": 1,
                "filename": "book_part_1.pdf",
                "start_page": 1,
                "end_page": 1,
                "status": "completed",
                "output_file": "part_1_output.md",
            },
            {
                "part": 2,
                "filename": "book_part_2.pdf",
                "start_page": 2,
                "end_page": 2,
                "status": "pending",
                "output_file": "",
            },
        ]
        write_progress(progress_path, chunks)

        part_1_output = progress_path.parent / "part_1_output.md"
        part_1_output.write_text("--- Page 1 ---\nContent 1", encoding="utf-8")

        part_2_temp = progress_path.parent / "part_2_temp.md"
        part_2_temp.write_text("--- Page 2 ---\nContent 2", encoding="utf-8")

        passed, failed, skipped = validate_chunk_module.run_validation(
            [1, 2], str(progress_path), str(progress_path.parent)
        )

        assert passed == 2
        assert failed == 0
        assert skipped == 0

    in_temporary_project(scenario)


def test_convert_to_docx_atomic_cleanup_on_failure() -> None:
    def scenario(project_dir: Path) -> None:
        md_path = project_dir / "input.md"
        docx_path = project_dir / "output.docx"
        preexisting_path = project_dir / "output.tmp.docx"
        md_path.write_text("Some content.", encoding="utf-8")
        preexisting_path.write_text("preserve me", encoding="utf-8")
        partial_outputs = []

        def fail_after_partial_output(command, **_kwargs):
            output_path = Path(command[command.index("-o") + 1])
            output_path.write_text("partial output", encoding="utf-8")
            partial_outputs.append(output_path)
            return SimpleNamespace(returncode=1, stderr="forced failure")

        original_which = convert_to_docx_module.shutil.which
        original_run = convert_to_docx_module.subprocess.run
        convert_to_docx_module.shutil.which = lambda _name: "pandoc"
        convert_to_docx_module.subprocess.run = fail_after_partial_output
        try:
            success = convert_to_docx_module.markdown_to_docx(
                str(md_path), str(docx_path)
            )
            assert success is False
            assert not docx_path.exists()
            assert preexisting_path.read_text(encoding="utf-8") == "preserve me"
            assert len(partial_outputs) == 1
            assert not partial_outputs[0].exists()
        finally:
            convert_to_docx_module.shutil.which = original_which
            convert_to_docx_module.subprocess.run = original_run

    in_temporary_project(scenario)


def test_convert_to_docx_scopes_footnotes_and_page_headings() -> None:
    def scenario(project_dir: Path) -> None:
        md_path = project_dir / "input.md"
        docx_path = project_dir / "output.docx"
        md_path.write_text(
            "--- Page 1 ---\nكلمة[^1] أولى.\n\n--- Footnotes ---\n\n"
            "[^1]: في الأصل: أولى\n\n"
            "--- Page 2 ---\nكلمة[^1] ثانية.\n\n[^1]: في الأصل: ثانية\n",
            encoding="utf-8",
        )
        prepared = convert_to_docx_module.scope_page_content(
            md_path.read_text(encoding="utf-8"), "صفحة"
        )
        assert "###### صفحة 2" in prepared
        assert prepared.count("[^p1-1]") == 2
        assert prepared.count("[^p2-1]") == 2
        assert "--- Page" not in prepared
        assert "Footnotes" not in prepared
        literal_and_cross_page = convert_to_docx_module.scope_page_content(
            "--- Page 1 ---\nregex [^0-9] note[^7]\n--- Page 2 ---\n[^7]: tail\n",
            "Page",
        )
        assert "[^0-9]" in literal_and_cross_page
        assert literal_and_cross_page.count("[^7]") == 2
        assert md_path.read_text(encoding="utf-8").count("[^1]") == 4

        if convert_to_docx_module.find_pandoc() is None:
            return
        assert convert_to_docx_module.markdown_to_docx(str(md_path), str(docx_path))
        with zipfile.ZipFile(docx_path) as docx_archive:
            notes_xml = docx_archive.read("word/footnotes.xml").decode("utf-8")
            document_xml = docx_archive.read("word/document.xml").decode("utf-8")
        assert "أولى" in notes_xml and "ثانية" in notes_xml
        assert 'w:val="Heading6"' in document_xml
        assert not list(project_dir.glob(".output.*"))

    in_temporary_project(scenario)


def convert_to_xml(project_dir: Path, markdown_text: str, *options: str) -> str:
    """Return the body and note XML that the real conversion produces."""
    (project_dir / "input.md").write_text(markdown_text, encoding="utf-8")
    process = run_script(
        "convert_to_docx.py", ["input.md", "output.docx", *options], project_dir
    )
    assert process.returncode == 0, process.stderr
    # Renamed, so that the next conversion of the same test may write its file.
    docx_path = (project_dir / "output.docx").replace(project_dir / "converted.docx")
    with zipfile.ZipFile(docx_path) as docx_archive:
        parts = [
            docx_archive.read(f"word/{name}.xml").decode("utf-8")
            for name in ("document", "footnotes")
        ]
    return "".join(parts)


def run_properties(document_xml: str, text: str) -> str:
    """Return the formatting of the run that holds the text."""
    for run in re.findall(r"<w:r>.*?</w:r>", document_xml, re.DOTALL):
        if text in "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", run)):
            return run
    raise AssertionError(f"No single run holds {text!r}")


def test_word_keeps_structure_without_blank_lines() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    def scenario(project_dir: Path) -> None:
        def convert(markdown_text: str) -> str:
            return convert_to_xml(project_dir, markdown_text)

        assert 'w:val="Heading2"' in convert("نص\n## عنوان")
        assert convert("الخيارات:\n- أ\n- ب").count("<w:numPr>") == 2
        for lines in ("صدر * عجز\nصدر * عجز", "١- أول\n٢- ثان", "المؤلف\nالناشر"):
            assert convert(lines).count("<w:br />") == 1
        assert "<w:numPr>" not in convert("(1) رواه مسلم.\n\n(2) رواه البخاري.")
        assert "1961. ثم سافر" in re.sub("<[^>]+>", "", convert("ولد\n1961. ثم سافر"))
        assert "Heading" not in convert("نص\n---\nنص\n=\nنص")

        table_xml = convert("نص:\n| أ | ب |\n| --- | --- |\n| ج<br>د | هـ |")
        assert table_xml.count("<w:tr>") == 2
        assert table_xml.count("<w:br />") == 1

        for row_end in (" |", ""):
            table = f"| أ | ب |\n| --- | --- |\n| ج | د | زائد{row_end}"
            assert "زائد" in convert(table)

        note_xml = convert('كلمة[^p1-1] "نص"...\n[^p1-1]: في الأصل: كلم')
        assert note_xml.count("<w:footnoteReference ") == 1
        assert '"نص"...' in re.sub("<[^>]+>", "", note_xml).replace("&quot;", '"')

        unlinked_xml = convert("نص\n[^p1-1]: حاشية بلا إحالة")
        assert "حاشية بلا إحالة" in unlinked_xml

        # Both spellings look alike, but NFC would replace the first.
        exact_text = "ٱلض\u0651\u064e\u0627\u0653ل\u0651\u0650ينَ"
        assert exact_text in convert(f"﴿{exact_text}﴾")

        numbering_xml = convert("3. ثالث\n4. رابع\n7. سابع")
        assert len(set(re.findall(r'<w:numId w:val="(\d+)"', numbering_xml))) == 2

    in_temporary_project(scenario)


def test_word_direction_and_languages_follow_the_text() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    def scenario(project_dir: Path) -> None:
        table = "\n\n| أ | ب |\n| --- | --- |\n| ج | د |\n"
        english = "--- Page 1 ---\nThe Prophet ﷺ taught us about الصلاة every day."
        english_xml = convert_to_xml(project_dir, english + table)
        assert "Page 1" in re.sub("<[^>]+>", "", english_xml)
        assert "<w:rtl />" in run_properties(english_xml, "الصلاة")
        assert "<w:rtl />" not in run_properties(english_xml, "taught")
        assert "<w:bidiVisual />" not in english_xml

        arabic = "--- Page 1 ---\nهذا درس في التعلم العميق و(Deep Learning) وتطبيقاته."
        arabic_xml = convert_to_xml(project_dir, arabic + table, "--lang", "de-DE")
        assert "صفحة 1" in re.sub("<[^>]+>", "", arabic_xml)
        assert "<w:bidiVisual />" in arabic_xml
        latin_run = run_properties(arabic_xml, "Learning")
        assert 'w:val="de-DE"' in latin_run and "<w:rtl />" not in latin_run
        assert "<w:rtl />" in run_properties(arabic_xml, "وتطبيقاته")

        forced_xml = convert_to_xml(project_dir, english, "--dir", "rtl")
        assert "صفحة 1" in re.sub("<[^>]+>", "", forced_xml)

    in_temporary_project(scenario)


def test_word_keeps_foreign_phrases_whole_without_their_punctuation() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    def scenario(project_dir: Path) -> None:
        def foreign_text(markdown_text: str, *options: str) -> str:
            document_xml = convert_to_xml(project_dir, markdown_text, *options)
            base_is_rtl = "--dir" in options
            foreign_texts = []
            for run in re.findall(r"<w:r>.*?</w:r>", document_xml, re.DOTALL):
                text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", run))
                if text and ("<w:rtl />" in run) != base_is_rtl:
                    foreign_texts.append(text)
            return "".join(foreign_texts)

        arabic_cases = {
            "نظام Windows 11 Pro في العمل.": "Windows 11 Pro",
            "لغة (Python)، ثم نكمل.": "Python",
            "نسخة Python 3.12، ثم غيرها.": "Python 3.12",
            "الدالة main() ثم C++.": "main()C++",
            "برنامج Excel (2016) ثم غيره.": "Excel",
        }
        for sentence, expected in arabic_cases.items():
            assert foreign_text(sentence, "--dir", "rtl") == expected
        verse = "Quoting ﴿قُلْ﴾ (الإخلاص: ١), and continuing."
        assert foreign_text(verse) == "﴿قُلْ﴾ (الإخلاص: ١)"

        detect_direction = convert_to_docx_module.detect_direction
        note = "س[^p1-1]\n\n--- Footnotes ---\n[^p1-1]: نص"
        assert detect_direction(note) == "rtl"

    in_temporary_project(scenario)


def test_split_opens_owner_password_pdf_and_rejects_user_password() -> None:
    def scenario(project_dir: Path) -> None:
        for name, user_password in (("restricted.pdf", ""), ("locked.pdf", "x")):
            writer = PdfWriter()
            writer.add_blank_page(width=72, height=72)
            writer.encrypt(user_password=user_password, owner_password="owner")
            with (project_dir / name).open("wb") as pdf_file:
                writer.write(pdf_file)

        _, total_pages = split_pdf_module.safe_load_pdf("restricted.pdf")
        assert total_pages == 1
        assert_raises(ValueError, lambda: split_pdf_module.safe_load_pdf("locked.pdf"))

    in_temporary_project(scenario)


def test_validation_isolates_unreadable_part_and_trims_marker_spaces() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        chunks = []
        for part in (1, 2):
            chunk = completed_chunk(part, part)
            chunk["status"] = "pending"
            chunk["output_file"] = ""
            chunks.append(chunk)
        write_progress(progress_path, chunks)
        (output_dir / "part_1_temp.md").write_bytes(b"\xff\xfe broken")
        (output_dir / "part_2_temp.md").write_text(
            "\ufeff--- Page 2 ---  \nText", encoding="utf-8"
        )

        counts = validate_chunk_module.run_validation(
            [1, 2], str(progress_path), str(output_dir)
        )
        assert counts == (1, 1, 0)
        saved_progress = json.loads(progress_path.read_text(encoding="utf-8"))
        assert saved_progress["chunks"][0]["status"] == "failed"
        saved_text = (output_dir / "part_2_output.md").read_text(encoding="utf-8")
        assert not saved_text.startswith("\ufeff")

    in_temporary_project(scenario)


def test_merge_reports_issues_and_keeps_files_until_clean() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        page_bodies = [
            "نص سليم ﴿الْأَبْتَرُ﴾",
            "",
            "کلمة[^p3-1] ﴿ناقص",
            "[نص غير مقروء لخلل مادي في الأصل: بقعة]",
        ]
        chunks = [completed_chunk(page, page) for page in range(1, 5)]
        write_progress(output_dir / "progress.json", chunks)
        for chunk, body in zip(chunks, page_bodies):
            (output_dir / chunk["output_file"]).write_text(
                f"--- Page {chunk['start_page']} ---\n{body}", encoding="utf-8"
            )
        completed_process = run_script(
            "merge_parts.py", ["--output-name", "renamed.md"], project_dir
        )
        report = completed_process.stdout
        assert completed_process.returncode == 0
        assert (project_dir / "md" / "renamed.md").is_file()
        assert "عدد الصفحات: 4" in report
        assert "صفحات بلا نص ولا وسم (1): 2" in report
        assert "صفحات فيها نص غير مقروء (1): 4" in report
        assert "حواش مُحال إليها بلا تعريف (1): 3" in report
        assert "أقواس قرآنية غير متزنة (1): 3" in report
        assert "(ک ی ﬁ ﬂ) (1): 3" in report
        assert (output_dir / "progress.json").is_file()
        assert (output_dir / "part_2_output.md").is_file()

        cleaned_process = run_script("merge_parts.py", ["--clean"], project_dir)
        assert cleaned_process.returncode == 0
        assert (project_dir / "md" / "renamed.md").is_file()
        assert not list(output_dir.iterdir())

    in_temporary_project(scenario)


def test_clean_refuses_run_that_was_not_merged() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        write_progress(progress_path, [completed_chunk(1, 1)])
        part_path = output_dir / "part_1_output.md"
        part_path.write_text("--- Page 1 ---\nText", encoding="utf-8")
        older_file = project_dir / "md" / "book.md"
        older_file.parent.mkdir()
        older_file.write_text("unrelated", encoding="utf-8")

        assert merge_parts_module.merge_parts(str(progress_path)) is False
        assert merge_parts_module.merge_parts(str(progress_path), None, True) is False
        assert part_path.is_file()
        assert progress_path.is_file()

    in_temporary_project(scenario)


def test_verse_spanning_two_pages_is_not_reported() -> None:
    def unbalanced_pages(*page_bodies: str) -> list[int]:
        return quality_module.find_unbalanced_quran_pages(
            list(enumerate(page_bodies, start=1))
        )

    assert unbalanced_pages("متن ﴿أول الآية", "آخرها﴾ متن ﴿آية﴾") == []
    assert unbalanced_pages("﴿أ", "ب﴾ ثم ﴿ج", "د﴾") == []
    assert unbalanced_pages("﴿أول الآية", "متن بلا قوس") == [1]
    assert unbalanced_pages("متن", "زائد﴾") == [2]
    assert unbalanced_pages("﴿آية ﴿أخرى﴾ متن") == [1]
    assert unbalanced_pages("﴿أولى ﴿١٣﴾ ثانية", "تكملتها ﴿١٤﴾ ثالثة﴾") == []
    assert unbalanced_pages("﴿بلا إغلاق", "﴿آية﴾", "﴿آية﴾") == [1]
    assert unbalanced_pages("﴾معكوس﴿", "متن") == [1]
    assert unbalanced_pages("﴿بداية", "نهاية﴾ زائد﴾ ﴿آية", "آخرها﴾") == [2]
    separate_pages = [(1, "﴿ناقصة"), (10, "زائد﴾")]
    assert quality_module.find_unbalanced_quran_pages(separate_pages) == [1, 10]


def test_mixed_heading_forms_are_reported_with_pages() -> None:
    def mixed(*page_bodies: str) -> list[str]:
        return quality_module.find_mixed_headings(list(enumerate(page_bodies, start=1)))

    assert mixed("### تذكّر:\nمتن", "### تذكر", "نص\n**تذكر**", "#### تذكر ٢") == [
        "- تذكّر: ### (2)؛ سطر عريض (1): 3؛ #### (1): 4"
    ]
    assert mixed("### تذكر", "### تذكر", "**تذكر**[^p3-1]") == [
        "- تذكر: ### (2)؛ سطر عريض (1): 3"
    ]
    assert mixed("### تدريب 1", "### تدريب 2", "### تدريب 3") == []
    assert mixed("# الصلاة", "## الصلاة") == []
    assert mixed("## باب الصلاة", "### باب الصيام", "## باب الزكاة") == []
    assert mixed("### تنبيه", "هذا **تنبيه** في المتن", "### تنبيه") == []


def test_book_decisions_survive_until_cleanup() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 2)
        request = image_render_request(project_dir, pdf_path, [1, 2])
        pdf_to_images_module.render_images(request)
        output_dir = project_dir / "output_parts"
        decisions_path = output_dir / "book_decisions.md"
        decisions_path.write_text("الباب #", encoding="utf-8")
        (output_dir / "sample.pdf").write_bytes(b"sample")

        pdf_to_images_module.render_images(request)
        assert decisions_path.read_text(encoding="utf-8") == "الباب #"

        temp_path = output_dir / "part_1_temp.md"
        temp_path.write_text(
            "--- Page 1 ---\n﴿ناقص\n--- Page 2 ---\nنص", encoding="utf-8"
        )
        assert run_script("validate_chunk.py", ["--all"], project_dir).returncode == 0
        assert run_script("merge_parts.py", [], project_dir).returncode == 0
        assert decisions_path.is_file()
        assert run_script("merge_parts.py", ["--clean"], project_dir).returncode == 0
        assert not list(output_dir.iterdir())

    in_temporary_project(scenario)


def split_book_with_numbered_widths(project_dir: Path, pages: str) -> Path:
    """Split a 60-page book whose page N is 100 + N points wide."""
    writer = PdfWriter()
    for page_number in range(1, 61):
        writer.add_blank_page(width=100 + page_number, height=72)
    pdf_path = project_dir / "book.pdf"
    with pdf_path.open("wb") as pdf_file:
        writer.write(pdf_file)
    result = run_script("splitt_pdf.py", [str(pdf_path), "--pages", pages], project_dir)
    assert result.returncode == 0, result.stderr
    return project_dir / "output_parts" / "sample.pdf"


def sampled_book_pages(sample_path: Path) -> list[int]:
    return [int(page.mediabox.width) - 100 for page in PdfReader(sample_path).pages]


def test_sample_holds_requested_pages_and_maps_them() -> None:
    def verify_sample(project_dir: Path) -> None:
        sample_path = split_book_with_numbered_widths(project_dir, "1-40")
        # Page 55 is outside the selection, like a printed table of contents.
        result = run_script("sample_pages.py", ["--pages", "27-29,3,55"], project_dir)
        assert result.returncode == 0, result.stderr
        assert sampled_book_pages(sample_path) == [3, 27, 28, 29, 55]
        assert "Sample pages 2-4 = book pages 27-29" in result.stdout
        assert "Sample pages 5-5 = book pages 55-55" in result.stdout

    in_temporary_project(verify_sample)


def test_comparison_sample_pairs_a_page_of_every_part_with_its_text() -> None:
    def scenario(project_dir: Path) -> None:
        sample_path = split_book_with_numbered_widths(project_dir, "1-40")
        output_dir = project_dir / "output_parts"
        result = run_script("sample_pages.py", ["--compare"], project_dir)
        assert result.returncode == 1 and "validate_chunk.py" in result.stderr

        for part, first_page in ((1, 1), (2, 21)):
            pages = [
                # The middle pages of the second part have no text to compare.
                f"--- Page {page} ---\n"
                + ("[صفحة فارغة فعلياً: فاصلة]" if page in (30, 31) else f"نص {page}")
                for page in range(first_page, first_page + 20)
            ]
            temp_path = output_dir / f"part_{part}_temp.md"
            temp_path.write_text("\n".join(pages), encoding="utf-8")
        assert run_script("validate_chunk.py", ["--all"], project_dir).returncode == 0
        result = run_script("sample_pages.py", ["--compare"], project_dir)
        assert result.returncode == 0, result.stderr
        assert sampled_book_pages(sample_path) == [10, 29]
        text = (output_dir / "sample.md").read_text(encoding="utf-8")
        assert text == "--- Page 10 ---\nنص 10\n\n--- Page 29 ---\nنص 29\n"

        assert run_script("merge_parts.py", [], project_dir).returncode == 0
        assert not list(output_dir.iterdir())

    in_temporary_project(scenario)


def test_default_sample_stays_in_the_selection() -> None:
    def verify_sample(project_dir: Path) -> None:
        sample_path = split_book_with_numbered_widths(project_dir, "11-50")
        result = run_script("sample_pages.py", [], project_dir)
        assert result.returncode == 0, result.stderr
        expected = [*range(11, 15), *range(29, 33), *range(47, 51)]
        assert sampled_book_pages(sample_path) == expected

    in_temporary_project(verify_sample)


def test_sample_refusals_write_nothing() -> None:
    def verify_refusals(project_dir: Path) -> None:
        result = run_script("sample_pages.py", ["--pages", "1-4"], project_dir)
        assert result.returncode == 1 and "Split the PDF first" in result.stderr
        assert not (project_dir / "output_parts").exists()

        sample_path = split_book_with_numbered_widths(project_dir, "1-60")
        result = run_script("sample_pages.py", ["--pages", "1-21"], project_dir)
        assert result.returncode == 1 and "at most 20" in result.stderr
        assert not sample_path.exists()

    in_temporary_project(verify_refusals)


def write_transcribed_part(project_dir: Path, body: str) -> None:
    """Leave a one-page run as it is once its transcription is done."""
    output_dir = project_dir / "output_parts"
    output_dir.mkdir()
    chunk = {**completed_chunk(1, 1), "status": "pending", "output_file": ""}
    write_progress(output_dir / "progress.json", [chunk])
    (output_dir / "part_1_temp.md").write_text(
        f"--- Page 1 ---\n{body}\n", encoding="utf-8"
    )


def test_finish_book_runs_every_step_with_the_chosen_riwayah() -> None:
    printed = "﴿مَلِكِ يَوْمِ الدِّينِ إِيَّاكَ نَعْبُدُ﴾"

    def finish(*options: str) -> str:
        texts = []

        def scenario(project_dir: Path) -> None:
            write_transcribed_part(project_dir, printed)
            result = run_script("finish_book.py", [*options], project_dir)
            assert result.returncode == 0, result.stderr
            assert (project_dir / "word" / "book.docx").is_file()
            assert not list((project_dir / "output_parts").iterdir())
            merged_path = project_dir / "md" / "book.md"
            texts.append(merged_path.read_text(encoding="utf-8"))

        in_temporary_project(scenario)
        return texts[0]

    assert printed not in finish()
    assert printed in finish("--riwayah", "other")


def test_finish_book_pauses_before_word_for_review() -> None:
    def pause(body: str, keeps_files: bool) -> None:
        def scenario(project_dir: Path) -> None:
            write_transcribed_part(project_dir, body)
            result = run_script("finish_book.py", ["--riwayah", "hafs"], project_dir)
            assert result.returncode == 3, result.stderr
            assert "Paused before Word" in result.stdout
            assert (project_dir / "md" / "book.md").is_file()
            assert not (project_dir / "word").exists()
            progress_path = project_dir / "output_parts" / "progress.json"
            assert progress_path.exists() == keeps_files

        in_temporary_project(scenario)

    pause("﴿ناقص", keeps_files=True)
    pause("### تذكر\nمتن\n### تذكر\nمتن\n**تذكر**\nمتن", keeps_files=False)


def test_finish_book_makes_the_epub_only_when_chosen() -> None:
    def scenario(project_dir: Path) -> None:
        write_transcribed_part(project_dir, "نص عربي")
        options = ["--epub", "كتاب التجربة"]
        result = run_script("finish_book.py", options, project_dir)
        assert result.returncode == 0, result.stderr
        with zipfile.ZipFile(project_dir / "epub" / "book.epub") as book:
            package = next(name for name in book.namelist() if name.endswith(".opf"))
            assert "كتاب التجربة" in book.read(package).decode("utf-8")

    def paused(project_dir: Path) -> None:
        write_transcribed_part(project_dir, "﴿ناقص")
        options = ["--epub", "كتاب التجربة"]
        result = run_script("finish_book.py", options, project_dir)
        assert result.returncode == 3, result.stderr
        assert 'convert_to_epub.py "md/book.md" "epub/book.epub"' in result.stdout

    def without_epub(project_dir: Path) -> None:
        write_transcribed_part(project_dir, "نص عربي")
        assert run_script("finish_book.py", [], project_dir).returncode == 0
        assert not (project_dir / "epub").exists()

    for operation in (scenario, paused, without_epub):
        in_temporary_project(operation)


def test_finish_book_keeps_corrections_made_after_validation() -> None:
    def scenario(project_dir: Path) -> None:
        write_transcribed_part(project_dir, "نص ناقص")
        assert run_script("validate_chunk.py", ["--all"], project_dir).returncode == 0
        part_path = project_dir / "output_parts" / "part_1_output.md"
        text = part_path.read_text(encoding="utf-8")
        part_path.write_text(text.replace("ناقص", "كامل"), encoding="utf-8")

        result = run_script("finish_book.py", ["--riwayah", "hafs"], project_dir)
        assert result.returncode == 0, result.stderr
        merged_path = project_dir / "md" / "book.md"
        assert "نص كامل" in merged_path.read_text(encoding="utf-8")

    in_temporary_project(scenario)


def test_finish_book_stops_at_the_first_failure() -> None:
    def scenario(project_dir: Path) -> None:
        write_transcribed_part(project_dir, "")
        result = run_script("finish_book.py", ["--riwayah", "hafs"], project_dir)
        assert result.returncode == 1
        assert "validate_chunk.py failed" in result.stderr
        assert "verify_quran.py" not in result.stdout
        assert not (project_dir / "md").exists()

        # An earlier Word file is found before any step runs.
        (project_dir / "word").mkdir()
        (project_dir / "word" / "book.docx").write_bytes(b"earlier")
        result = run_script("finish_book.py", ["--riwayah", "hafs"], project_dir)
        assert result.returncode == 1 and "already exists" in result.stderr
        assert "validate_chunk.py" not in result.stdout

    in_temporary_project(scenario)


def test_merge_prints_decisions_before_deleting_them() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        chunk = completed_chunk(1, 1)
        chunk.update(end_page=3)
        write_progress(output_dir / "progress.json", [chunk])
        (output_dir / chunk["output_file"]).write_text(
            "--- Page 1 ---\n### تذكر\n--- Page 2 ---\n### تذكر\n"
            "--- Page 3 ---\n**تذكر**",
            encoding="utf-8",
        )
        decisions_path = output_dir / "book_decisions.md"
        decisions_path.write_text("عنوان الصندوق ###", encoding="utf-8")

        process = run_script("merge_parts.py", [], project_dir)
        assert process.returncode == 0, process.stderr
        assert "عنوان الصندوق ###" in process.stdout
        assert not decisions_path.exists()

    in_temporary_project(scenario)


def test_validation_rejects_untagged_empty_page() -> None:
    def scenario(project_dir: Path) -> None:
        output_dir = project_dir / "output_parts"
        output_dir.mkdir()
        progress_path = output_dir / "progress.json"
        chunk = completed_chunk(1, 1)
        chunk.update(end_page=2, status="pending", output_file="")
        write_progress(progress_path, [chunk])
        temp_path = output_dir / "part_1_temp.md"
        temp_path.write_text("--- Page 1 ---\nنص\n--- Page 2 ---\n\n", encoding="utf-8")

        failed_process = run_script("validate_chunk.py", ["1"], project_dir)
        assert failed_process.returncode == 1
        assert "neither text nor a tag: [2]" in failed_process.stdout
        assert temp_path.is_file()

        temp_path.write_text(
            "--- Page 1 ---\n\n--- Page 2 ---\nنص", encoding="utf-8-sig"
        )
        bom_process = run_script("validate_chunk.py", ["1"], project_dir)
        assert bom_process.returncode == 1
        assert "neither text nor a tag: [1]" in bom_process.stdout

        temp_path.write_text(
            "--- Page 1 ---\nنص\n--- Page 2 ---\n[صفحة فارغة فعلياً: فاصلة]",
            encoding="utf-8",
        )
        assert run_script("validate_chunk.py", ["1"], project_dir).returncode == 0
        assert (output_dir / "part_1_output.md").is_file()

    in_temporary_project(scenario)


def test_pdf_to_images_grayscale_renders_and_resumes() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "mono.pdf"
        create_pdf(pdf_path, 2, width=73, height=72)

        first_run = run_script(
            "pdf_to_images.py",
            [str(pdf_path), "--grayscale"],
            project_dir,
        )
        assert first_run.returncode == 0, first_run.stderr

        image_paths = sorted((project_dir / "output_images").glob("chunk_*/*.jpg"))
        assert len(image_paths) == 2
        for image_path in image_paths:
            with Image.open(image_path) as image:
                assert image.format == "JPEG"
                assert image.mode == "L"

        first_bytes = [path.read_bytes() for path in image_paths]
        progress = json.loads(
            (project_dir / "output_parts" / "progress.json").read_text(encoding="utf-8")
        )
        assert progress["color_mode"] == "L"

        resumed_run = run_script(
            "pdf_to_images.py",
            [str(pdf_path), "--grayscale"],
            project_dir,
        )
        assert resumed_run.returncode == 0, resumed_run.stderr
        assert [path.read_bytes() for path in image_paths] == first_bytes

    in_temporary_project(scenario)


def test_pdf_to_images_rejects_color_mode_mismatch() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 1)

        for case_name, initial_gray, second_gray in (
            ("rgb_then_gray", False, True),
            ("gray_then_rgb", True, False),
        ):
            case_dir = project_dir / case_name
            case_dir.mkdir()
            first_request = image_render_request(
                case_dir, pdf_path, [1], grayscale=initial_gray
            )
            pdf_to_images_module.render_images(first_request)
            progress_path = first_request.parts_dir / "progress.json"
            original_state = progress_path.read_text(encoding="utf-8")

            mismatched_request = image_render_request(
                case_dir, pdf_path, [1], grayscale=second_gray
            )
            assert_raises(
                RuntimeError,
                lambda req=mismatched_request: pdf_to_images_module.render_images(req),
            )
            assert progress_path.read_text(encoding="utf-8") == original_state

    in_temporary_project(scenario)


def test_pdf_to_images_resumes_state_without_color_mode_as_rgb() -> None:
    def scenario(project_dir: Path) -> None:
        pdf_path = project_dir / "book.pdf"
        create_pdf(pdf_path, 1)
        request = image_render_request(project_dir, pdf_path, [1])
        pdf_to_images_module.render_images(request)
        progress_path = request.parts_dir / "progress.json"
        legacy_state = json.loads(progress_path.read_text(encoding="utf-8"))
        del legacy_state["color_mode"]
        progress_path.write_text(json.dumps(legacy_state), encoding="utf-8")

        pdf_to_images_module.render_images(request)
        gray_request = image_render_request(project_dir, pdf_path, [1], grayscale=True)
        assert_raises(
            RuntimeError,
            lambda: pdf_to_images_module.render_images(gray_request),
        )

    in_temporary_project(scenario)


def printed_form(quote: str) -> str:
    """Return the text of the Complex for a quote that must agree with it."""
    match = QURAN.compare((quote,))
    assert match.kind == "agrees", (quote, match)
    return match.texts[0]


def test_bundled_quran_files_are_the_published_ones() -> None:
    fingerprints = {
        quran_module.QURAN_PATH: (
            "b997f86a88bca78d45f9b1b75b5d4fe0b783c29791d5609931542f33121a9baa"
        ),
        quran_font_module.FONT_PATH: (
            "5c47602425fb4190327ab9e1a2e8ed2f53dceaf595d8ccc29ac32b8b209ad398"
        ),
    }
    for path, fingerprint in fingerprints.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == fingerprint


def test_every_ayah_agrees_with_itself() -> None:
    assert len(QURAN.ayahs) == 6236
    for ayah in QURAN.ayahs:
        assert printed_form(ayah["text"]) == ayah["text"]


def test_agreeing_quotes_take_the_text_of_the_complex() -> None:
    def ayah_text(surah: int, ayah: int) -> str:
        return next(
            record["text"]
            for record in QURAN.ayahs
            if (record["surah"], record["ayah"]) == (surah, ayah)
        )

    whole = "إن الذين كفروا سواء عليهم أأنذرتهم أم لم تنذرهم لا يؤمنون"
    assert printed_form(whole) == ayah_text(2, 6)
    part = printed_form("خَتَمَ اللَّهُ عَلَىٰ قُلُوبِهِمْ")
    assert ayah_text(2, 7).startswith(part)
    two_ayahs = "فَصَلِّ لِرَبِّكَ وَانْحَرْ إِنَّ شَانِئَكَ هُوَ الْأَبْتَرُ"
    assert printed_form(two_ayahs) == f"{ayah_text(108, 2)} {ayah_text(108, 3)}"
    # The conjunction is often left out of a quotation.
    assert ayah_text(108, 2).endswith(printed_form("انْحَرْ"))


def test_basmala_is_read_apart_from_the_first_verse() -> None:
    text = "﴿بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ\nقُلْ هُوَ اللَّهُ أَحَدٌ﴾"
    passages = quran_quotes_module.find_quotes(text).passages
    quotes = [text[slice(*span)] for passage in passages for span in passage]
    assert len(passages) == 2
    assert [QURAN.compare((quote,)).kind for quote in quotes] == ["agrees"] * 2


def test_different_letters_and_marks_are_never_replaced() -> None:
    differing = {
        "يَظْلَمُونَ": "",
        "إِلَّا لِمَا ظَهَرَ مِنْهَا": "24:31",
        "جَهَارًا": "71:8",
        "يُغْنِيهِمُ": "",
        "مَلِكِ يَوْمِ الدِّينِ": "1:4",
        "وَلَمَن دَخَلَ": "71:28",
        "إِذَا كَرَّةٌ": "79:12",
    }
    for quote, place in differing.items():
        match = QURAN.compare((quote,))
        assert match.kind == "differs", (quote, match)
        assert match.place == place, (quote, match)
    assert QURAN.compare(("زيد بن حارثة",)).kind == "absent"


def test_spelling_differences_are_not_reported() -> None:
    quotes = (
        "يَرْجُو",
        "أُولُو الْأَلْبَابِ",
        "مُلَاقُو رَبِّهِمْ",
        "فَاسْأَلُوا أَهْلَ الذِّكْرِ",
        "الْأُمِّيِّينَ",
        "يُحْيِي",
        "الرِّبَا",
        "نَبَأُ الَّذِينَ",
        "جَاؤُوا",
        "اللَّائِي",
        "أَنْ لَا تَعْبُدُوا",
        "أَنْ لَا يَسْجُدُوا",
        "أَلَّا إِلَهَ إِلَّا أَنْتَ",
        "رَّبِّهِمْ",
        "لاَ",
        "اللَّيْلِ",
        "شَيْئًا",
        "الْآخِرَةِ",
        "هَؤُلَاءِ",
        "الصَّلَٰوةَ",
        "هَذَا رَبِّي",
        "رِیحُكُمْ",
    )
    for quote in quotes:
        match = QURAN.compare((quote,))
        assert match.kind in ("agrees", "ambiguous"), (quote, match)


def test_words_with_several_forms_take_the_nearest() -> None:
    assert "\u0651" in printed_form("لَّكُمْ")
    assert "\u0651" not in printed_form("لَكُمْ")
    # Without marks, "من" may be either of two words.
    assert QURAN.compare(("من",)).kind == "ambiguous"
    # The place is named only when there is no other.
    assert QURAN.compare(("لَكُمْ",)).place == ""
    # It stands before "لَّمۡ" everywhere, and is no short form of "كَأَنَّ".
    assert printed_form("كَأَن") == "كَأَن"
    assert QURAN.compare(("شَانِئَكَ",)).place == "108:3"


def write_verified_parts(project_dir: Path, *part_texts: str) -> list[Path]:
    """Create a run whose parts passed the validation."""
    parts_dir = project_dir / "output_parts"
    parts_dir.mkdir()
    chunks = [completed_chunk(part, part) for part in range(1, len(part_texts) + 1)]
    write_progress(parts_dir / "progress.json", chunks)
    paths = [parts_dir / chunk["output_file"] for chunk in chunks]
    for path, part_text in zip(paths, part_texts):
        path.write_text(part_text, encoding="utf-8")
    return paths


SPLIT_VERSE_PARTS = (
    "--- Page 1 ---\nقَالَ مُؤَلِّفُهُ: ﴿إِنَّ شَانِئَكَ[^p1-1]\n\n"
    "--- Footnotes ---\n[^p1-1]: مثل ﴿قُلْ هُوَ اللَّهُ أَحَدٌ﴾ مِنْهُ.\n",
    "--- Page 2 ---\nهُوَ الْأَبْتَرُ﴾ ثُمَّ ﴿يُغْنِيهِمُ اللَّهُ﴾ "
    "و﴿اللَّهُ الصَّمَدُ ﴿٢﴾ لَمْ يَلِدْ وَلَمْ يُولَدْ﴾.\n"
    "ثُمَّ ﴿قَالَ كَلَامًا بِلَا قَوْسٍ.\n",
)


def test_verify_quran_replaces_only_agreeing_verse_text() -> None:
    def scenario(project_dir: Path) -> None:
        paths = write_verified_parts(project_dir, *SPLIT_VERSE_PARTS)
        report_path = project_dir / "output_parts" / "quran_report.md"
        report = run_script("verify_quran.py", [], project_dir)
        assert report.returncode == 0, report.stderr
        assert [path.read_text("utf-8") for path in paths] == list(SPLIT_VERSE_PARTS)

        first_run = run_script("verify_quran.py", ["--apply"], project_dir)
        assert first_run.returncode == 0, first_run.stderr
        expected = (
            SPLIT_VERSE_PARTS[0]
            .replace("إِنَّ شَانِئَكَ", printed_form("إِنَّ شَانِئَكَ"))
            .replace(
                "قُلْ هُوَ اللَّهُ أَحَدٌ", printed_form("قُلْ هُوَ اللَّهُ أَحَدٌ")
            ),
            SPLIT_VERSE_PARTS[1]
            .replace("هُوَ الْأَبْتَرُ", printed_form("هُوَ الْأَبْتَرُ"))
            .replace("اللَّهُ الصَّمَدُ", printed_form("اللَّهُ الصَّمَدُ"))
            .replace(
                "لَمْ يَلِدْ وَلَمْ يُولَدْ", printed_form("لَمْ يَلِدْ وَلَمْ يُولَدْ")
            ),
        )
        assert tuple(path.read_text("utf-8") for path in paths) == expected
        assert "صفحة 2: (مواضع متعددة) المكتوب «يُغْنِيهِمُ»" in first_run.stdout
        assert "صفحة 2: قوس بلا نظير" in first_run.stdout
        assert "واستُبدل الآن: 5." in first_run.stdout
        saved_report = report_path.read_text("utf-8")
        assert "صفحة 1: «إِنَّ شَانِئَكَ» ←" in saved_report

        second_run = run_script("verify_quran.py", ["--apply"], project_dir)
        assert second_run.returncode == 0, second_run.stderr
        assert "واستُبدل الآن: 0." in second_run.stdout
        assert tuple(path.read_text("utf-8") for path in paths) == expected
        replaced = saved_report.partition("## ما استُبدل")[2]
        assert report_path.read_text("utf-8").endswith(replaced)

    in_temporary_project(scenario)


def test_verify_quran_corrects_only_likely_slips() -> None:
    slip = "لَهَبٍ وَتَبَّ مَا أُغْنَىٰ عَنْهُ مَالُهُ"
    untouched = (
        # Too short to tell a slip from another reading.
        "﴿مَلِكِ يَوْمِ الدِّينِ﴾",
        # The reader or the mistake is named, so the form is meant.
        f"وقرأ نافع ﴿{slip}﴾",
        f"وقال حمزة: ﴿{slip}﴾",
        f"وعن أبي عمرو: ﴿{slip}﴾",
        f"من الأخطاء الشائعة ضم الهمزة: ﴿{slip}﴾",
        f"صوِّب الضبط فيما يأتي:\n(١) ﴿{slip}﴾",
        # A whole word is another one, which the script must not guess.
        f"﴿{slip.replace('أُغْنَىٰ', 'ظَلَمُوا')}﴾",
        # Two marks differ.
        f"﴿{slip.replace('مَالُهُ', 'مَالَهُ')}﴾",
    )
    page = "--- Page 1 ---\n"
    corrected = verify_quran_module.verify_text(f"{page}﴿{slip}﴾", QURAN, True)
    intended = printed_form(slip.replace("أُغْنَىٰ", "أَغْنَىٰ"))
    assert corrected.text == f"{page}﴿{intended}﴾"
    assert (len(corrected.corrected), corrected.review) == (1, [])
    for quote in untouched:
        result = verify_quran_module.verify_text(page + quote, QURAN, True)
        assert result.text == page + quote, quote
        assert (len(result.review), result.corrected) == (1, []), quote
    unchanged = verify_quran_module.verify_text(f"{page}﴿{slip}﴾", QURAN, False)
    assert unchanged.text == f"{page}﴿{slip}﴾"


def test_verse_split_between_two_parts_is_one_passage() -> None:
    first_half, second_half = "الْحَمْدُ لِلَّهِ رَبِّ", "الْعَالَمِينَ"
    parts = (f"--- Page 1 ---\n﴿{first_half}", f"--- Page 2 ---\n{second_half}﴾\n")
    text = verify_quran_module.PART_BREAK.join(parts)
    (passage,) = quran_quotes_module.find_quotes(text).passages
    assert [text[slice(*span)] for span in passage] == [first_half, second_half]


def test_verse_split_after_a_page_with_notes_is_one_passage() -> None:
    first_half, second_half = "الْحَمْدُ لِلَّهِ رَبِّ", "الْعَالَمِينَ"
    pages = (
        f"--- Page 1 ---\nمتن[^p1-1] ﴿{first_half}\n--- Footnotes ---\n"
        "[^p1-1]: حاشية ﴿عَلَّمَ الْقُرْآنَ﴾.\n",
        f"--- Page 2 ---\n{second_half}﴾\n",
    )
    for text in ("".join(pages), verify_quran_module.PART_BREAK.join(pages)):
        passages = quran_quotes_module.find_quotes(text).passages
        quotes = [[text[slice(*span)] for span in passage] for passage in passages]
        assert quotes == [[first_half, second_half], ["عَلَّمَ الْقُرْآنَ"]], quotes
        verified = verify_quran_module.verify_text(text, QURAN, True).text
        styled = convert_to_docx_module.style_verses(verified)
        for result in (verified, re.sub(r"\[([^]^]+)\]\{[^}]*\}", r"\1", styled)):
            assert "\n--- Page 2 ---\n" in result, result
            verses = quran_quotes_module.find_quotes(result).passages
            assert all(result[slice(*s)] in QURAN.text for v in verses for s in v)
        assert styled.count("custom-style") == 3, styled


def test_verse_reopened_by_the_next_part_is_joined() -> None:
    def scenario(project_dir: Path) -> None:
        first, second = write_verified_parts(
            project_dir,
            "--- Page 1 ---\nقال: ﴿الْحَمْدُ لِلَّهِ رَبِّ\n\n--- Footnotes ---\n"
            "[^p1-1]: مثل ﴿اللَّهُ الصَّمَدُ﴾.\n",
            "--- Page 2 ---\n\n﴿الْعَالَمِينَ﴾ ثم ﴿اللَّهُ الصَّمَدُ﴾.\n",
        )
        assert run_script("verify_quran.py", ["--apply"], project_dir).returncode == 0
        report = (project_dir / "output_parts" / "quran_report.md").read_text(
            encoding="utf-8"
        )
        assert "والأقواس بلا نظير: 0" in report, report
        assert "قال: ﴿ٱلۡحَمۡدُ" in first.read_text(encoding="utf-8")
        assert "\n\nٱلۡعَٰلَمِينَ﴾ ثم ﴿" in second.read_text(encoding="utf-8")

    in_temporary_project(scenario)
    # Closed verses, and an ayah number at the top of a page, keep their brackets.
    for text in (
        "--- Page 1 ---\n﴿أ﴾\n--- Page 2 ---\n﴿ب﴾",
        "--- Page 1 ---\n﴿أ\n--- Page 2 ---\n﴿٢﴾ ب﴾",
        "--- Page 1 ---\n﴿أ\n--- Page 2 ---\nب\n--- Page 3 ---\n﴿ج﴾",
    ):
        assert verify_quran_module.join_reopened_verses(text) == text


def test_withheld_pages_are_reported() -> None:
    text = "--- Page 1 ---\nنص\n--- Page 2 ---\n[صفحة لم تُفرَّغ: منعها المرشح]\n"
    report = "\n".join(quality_module.build_report(text))
    assert "صفحات لم تُفرَّغ وتحتاج إلى إكمال (1): 2" in report, report


def test_verify_quran_leaves_other_riwayat_untouched() -> None:
    def scenario(project_dir: Path) -> None:
        paths = write_verified_parts(project_dir, *SPLIT_VERSE_PARTS)
        options = ["--apply", "--riwayah", "other"]
        completed = run_script("verify_quran.py", options, project_dir)
        assert completed.returncode == 0, completed.stderr
        assert [path.read_text("utf-8") for path in paths] == list(SPLIT_VERSE_PARTS)
        report_path = project_dir / "output_parts" / "quran_report.md"
        assert "يُغْنِيهِمُ" in report_path.read_text("utf-8")

    in_temporary_project(scenario)


def test_verify_quran_needs_validated_parts_and_merge_removes_its_report() -> None:
    def scenario(project_dir: Path) -> None:
        text = "--- Page 1 ---\n﴿اللَّهُ الصَّمَدُ﴾\n"
        write_verified_parts(project_dir, text)
        progress_path = project_dir / "output_parts" / "progress.json"
        state = progress_path.read_text("utf-8")
        progress_path.write_text(state.replace("completed", "pending"), "utf-8")
        assert run_script("verify_quran.py", [], project_dir).returncode == 1

        progress_path.write_text(state, "utf-8")
        assert run_script("verify_quran.py", [], project_dir).returncode == 0
        assert merge_parts_module.merge_parts(progress_path)
        assert not list(progress_path.parent.iterdir())

    in_temporary_project(scenario)


def test_word_shows_verified_verses_in_the_embedded_font() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    def scenario(project_dir: Path) -> None:
        verse = printed_form("لَا يَظْلِمُ النَّاسَ شَيْئًا")
        text = f"--- Page 1 ---\nقال: ﴿{verse}﴾ وقرئ ﴿مَلْكِ﴾ في Hafs.\n"
        document_xml = convert_to_xml(project_dir, text)
        # The brackets stay outside: the font has no glyph for them.
        assert f">{verse}</w:t>" in document_xml
        assert '<w:rStyle w:val="Quran" />' in run_properties(document_xml, verse)
        assert "<w:rtl />" in run_properties(document_xml, verse)
        assert "Quran" not in run_properties(document_xml, "مَلْكِ")
        assert "en-US" in run_properties(document_xml, "Hafs")
        with zipfile.ZipFile(project_dir / "converted.docx") as document:
            embedded = document.read("word/fonts/quran.odttf")
            font_table = document.read("word/fontTable.xml").decode("utf-8")
            assert "<w:embedTrueTypeFonts />" in document.read(
                "word/settings.xml"
            ).decode("utf-8")
        key = bytes.fromhex(
            re.search(r'fontKey="{([^}]+)}', font_table)[1].replace("-", "")
        )
        head = bytes(
            byte ^ key[15 - index % 16] for index, byte in enumerate(embedded[:32])
        )
        assert head + embedded[32:] == quran_font_module.FONT_PATH.read_bytes()

    in_temporary_project(scenario)


def test_word_keeps_note_numbers_after_square_brackets() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    with tempfile.TemporaryDirectory() as directory:
        document_xml = convert_to_xml(
            Path(directory),
            "--- Page 1 ---\nقال تعالى [الكهف: ١٣](١) و[الآية](Q:2:255) ثم `a[0](x)` "
            "و[الموقع](https://example.com).\n",
        )

    text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", document_xml))
    assert "[الكهف: ١٣](١)" in text, text
    assert "(Q:2:255)" in text, text
    assert "a[0](x)" in text, text
    assert document_xml.count("<w:hyperlink") == 1


def test_word_keeps_notes_before_colons_and_prices() -> None:
    page_body = "مقاساته[^1]:\n--- Footnotes ---\n[^1]: بالسنتيمتر.\n"
    assert quality_module.inspect_page(page_body) == []
    if convert_to_docx_module.find_pandoc() is None:
        return

    with tempfile.TemporaryDirectory() as directory:
        document_xml = convert_to_xml(
            Path(directory),
            "--- Page 1 ---\nدفعت 5$، ثم 12$، والمربع $7^2 = 49$ و`5$ + 6$`.\n"
            + page_body,
        )

    text = "".join(re.findall(r"<w:t[ >][^<]*", document_xml))
    assert "[^" not in text, text
    assert document_xml.count("<w:footnoteReference ") == 1
    assert document_xml.count("<m:oMath>") == 1
    assert "5$، ثم 12$، والمربع" in re.sub(r"<w:t[^>]*>", "", text), text
    assert "5$ + 6$" in text, text


FIRST_IKHLAS_VERSE = QURAN.ayahs[-15]["text"]
EPUB_SAMPLE = f"""--- Page 1 ---
# الباب الأول
نص[^1] فيه Windows 11.
--- Footnotes ---
[^1]: حاشية أولى.
--- Page 2 ---
# English Title
## فصل
--- Page 3 ---
تتمة[^1] <u>النص.
﴿{FIRST_IKHLAS_VERSE}﴾
--- Footnotes ---
[^1]: حاشية ثانية.
--- Page 3 ---
"""


def convert_to_epub(project_dir: Path, markdown_text: str, *options: str) -> dict:
    """Return the text files of the book that the real conversion produces."""
    (project_dir / "input.md").write_text(markdown_text, encoding="utf-8")
    process = run_script(
        "convert_to_epub.py", ["input.md", "book.epub", *options], project_dir
    )
    assert process.returncode == 0, process.stderr
    with zipfile.ZipFile(project_dir / "book.epub") as book:
        assert book.infolist()[0].filename == "mimetype"
        assert book.infolist()[0].compress_type == zipfile.ZIP_STORED
        texts = {
            name.removeprefix("EPUB/"): book.read(name).decode("utf-8")
            for name in book.namelist()
            if name.endswith((".xhtml", ".opf"))
        }
        texts["fonts"] = [name for name in book.namelist() if name.endswith(".ttf")]
    for name, text in texts.items():
        if name != "fonts":
            ElementTree.fromstring(text)
    return texts


def test_epub_links_every_page_heading_and_note() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    with tempfile.TemporaryDirectory() as directory:
        book = convert_to_epub(Path(directory), EPUB_SAMPLE, "--title", "كتاب & آخر")

    pages = re.findall(
        r'<li><a href="(text/[^#"]+)#(page-[^"]+)">(\d+)</a></li>', book["nav.xhtml"]
    )
    assert [number for *_, number in pages] == ["1", "2", "3", "3"]
    assert len({(name, identifier) for name, identifier, _ in pages}) == 4
    for name, identifier, number in pages:
        assert re.search(
            f'<div id="{identifier}"[^>]*aria-label="{number}"', book[name]
        )
    # Page 2 opens with a chapter, so it belongs to the file of that chapter.
    second = book["text/ch002.xhtml"]
    assert second.index('id="page-2"') < second.index("<h1")
    assert "English Title" in book["nav.xhtml"] and "فصل" in book["nav.xhtml"]
    assert "ocr-page" not in "".join(map(str, book.values()))
    for name, note in (("ch001", "حاشية أولى."), ("ch002", "حاشية ثانية.")):
        chapter = book[f"text/{name}.xhtml"]
        assert 'href="#fn1"' in chapter and 'id="fnref1"' in chapter
        assert re.search(rf'<a href="#fnref1" role="doc-backlink".*{note}', chapter)


def test_epub_note_has_one_way_back_with_older_pandoc() -> None:
    # What Pandoc 3.8.3 writes; since 3.9 the note opens with its own text.
    note = (
        '<aside epub:type="footnote" role="doc-footnote" id="fn1">\n<p>'
        '<a href="#fnref1" class="footnote-back" role="doc-backlink">1</a>. '
        "حاشية أولى.</p>\n</aside>"
    )
    chapter = convert_to_epub_module.finish_chapter(note, "rtl")
    assert chapter.count("<a ") == 1, chapter
    assert "1.</a> حاشية أولى.</p>" in chapter, chapter


def test_epub_marks_direction_language_and_verses() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    with tempfile.TemporaryDirectory() as directory:
        arabic = convert_to_epub(Path(directory), EPUB_SAMPLE)
    with tempfile.TemporaryDirectory() as directory:
        german = convert_to_epub(
            Path(directory),
            "--- Page 1 ---\n# Das Gebet\nDas Wort صلاة ist arabisch.\n",
            "--lang",
            "de-DE",
        )

    assert 'page-progression-direction="rtl"' in arabic["content.opf"]
    for name in ("nav.xhtml", "text/ch001.xhtml", "text/ch002.xhtml"):
        assert 'dir="rtl"' in re.search("<html[^>]*>", arabic[name])[0], name
    # An English title must not turn the Arabic chapter under it.
    assert not re.search("<section[^>]* dir=", arabic["text/ch002.xhtml"])
    assert re.search('<h1[^>]*dir="ltr"', arabic["text/ch002.xhtml"])
    assert 'lang="en-US"' in arabic["text/ch001.xhtml"]
    verse_span = f'data-custom-style="Quran">{FIRST_IKHLAS_VERSE}</span>'
    assert verse_span in arabic["text/ch002.xhtml"]
    assert len(arabic["fonts"]) == 1 and not german["fonts"]
    root = re.search("<html[^>]*>", german["text/ch001.xhtml"])[0]
    assert 'lang="de-DE"' in root and 'dir="ltr"' in root
    span = re.search("<span[^>]*>صلاة</span>", german["text/ch001.xhtml"])[0]
    assert 'lang="ar"' in span and 'dir="rtl"' in span


def test_epub_replaces_no_file_and_leaves_none_behind() -> None:
    if convert_to_docx_module.find_pandoc() is None:
        return

    with tempfile.TemporaryDirectory() as directory:
        project_dir = Path(directory)
        convert_to_epub(project_dir, EPUB_SAMPLE)
        first_book = (project_dir / "book.epub").read_bytes()
        process = run_script(
            "convert_to_epub.py", ["input.md", "book.epub"], project_dir
        )

        assert process.returncode == 1 and "not overwritten" in process.stderr
        assert (project_dir / "book.epub").read_bytes() == first_book
        assert sorted(path.name for path in project_dir.iterdir()) == [
            "book.epub",
            "input.md",
        ]


TESTS = [
    test_page_ranges_keep_only_document_intersection,
    test_invalid_selection_creates_no_workspace,
    test_split_preserves_every_nonempty_workspace,
    test_split_writes_canonical_selected_page_state,
    test_external_pdf_split_outputs_stay_in_cwd,
    test_pdf_to_images_renders_fixed_jpegs_and_resumes,
    test_pdf_to_images_grayscale_renders_and_resumes,
    test_pdf_to_images_rejects_color_mode_mismatch,
    test_pdf_to_images_resumes_state_without_color_mode_as_rgb,
    test_pdf_to_images_caps_long_edge_without_changing_aspect_ratio,
    test_full_page_scan_prevents_upscale_and_preserves_overlay,
    test_sideways_full_page_scan_is_not_enlarged,
    test_external_pdf_image_outputs_stay_in_cwd,
    test_pdf_to_images_preserves_invalid_progress,
    test_validation_commits_state_before_removing_raw_file,
    test_validation_cli_missing_progress_exits_with_failure,
    test_merge_aborts_when_validated_part_is_missing,
    test_merge_rejects_output_path_escape,
    test_merge_ignores_untrusted_project_root,
    test_image_merge_removes_tracked_jpegs,
    test_merge_preserves_existing_final_output,
    test_merge_allows_identical_page_contents,
    test_convert_to_docx_conversion,
    test_convert_to_docx_raises_on_overwrite,
    test_custom_page_range_single_chunk_cleanup,
    test_validation_resume_all_completed_chunks,
    test_convert_to_docx_atomic_cleanup_on_failure,
    test_convert_to_docx_scopes_footnotes_and_page_headings,
    test_split_opens_owner_password_pdf_and_rejects_user_password,
    test_validation_isolates_unreadable_part_and_trims_marker_spaces,
    test_merge_reports_issues_and_keeps_files_until_clean,
    test_clean_refuses_run_that_was_not_merged,
    test_verse_spanning_two_pages_is_not_reported,
    test_validation_rejects_untagged_empty_page,
    test_mixed_heading_forms_are_reported_with_pages,
    test_book_decisions_survive_until_cleanup,
    test_merge_prints_decisions_before_deleting_them,
    test_sample_holds_requested_pages_and_maps_them,
    test_comparison_sample_pairs_a_page_of_every_part_with_its_text,
    test_default_sample_stays_in_the_selection,
    test_sample_refusals_write_nothing,
    test_finish_book_runs_every_step_with_the_chosen_riwayah,
    test_finish_book_pauses_before_word_for_review,
    test_finish_book_makes_the_epub_only_when_chosen,
    test_finish_book_keeps_corrections_made_after_validation,
    test_finish_book_stops_at_the_first_failure,
    test_full_page_image_sets_a_readable_page_size,
    test_info_only_lists_authored_links_and_bookmarks,
    test_word_keeps_structure_without_blank_lines,
    test_word_direction_and_languages_follow_the_text,
    test_word_keeps_foreign_phrases_whole_without_their_punctuation,
    test_bundled_quran_files_are_the_published_ones,
    test_every_ayah_agrees_with_itself,
    test_agreeing_quotes_take_the_text_of_the_complex,
    test_basmala_is_read_apart_from_the_first_verse,
    test_different_letters_and_marks_are_never_replaced,
    test_spelling_differences_are_not_reported,
    test_words_with_several_forms_take_the_nearest,
    test_verify_quran_replaces_only_agreeing_verse_text,
    test_verify_quran_corrects_only_likely_slips,
    test_verse_split_between_two_parts_is_one_passage,
    test_verse_split_after_a_page_with_notes_is_one_passage,
    test_verse_reopened_by_the_next_part_is_joined,
    test_withheld_pages_are_reported,
    test_verify_quran_leaves_other_riwayat_untouched,
    test_verify_quran_needs_validated_parts_and_merge_removes_its_report,
    test_word_shows_verified_verses_in_the_embedded_font,
    test_word_keeps_note_numbers_after_square_brackets,
    test_word_keeps_notes_before_colons_and_prices,
    test_epub_links_every_page_heading_and_note,
    test_epub_note_has_one_way_back_with_older_pandoc,
    test_epub_marks_direction_language_and_verses,
    test_epub_replaces_no_file_and_leaves_none_behind,
]


def main() -> int:
    failures = []
    for test_function in TESTS:
        try:
            test_function()
            print(f"PASS: {test_function.__name__}")
        except Exception as error:
            failures.append((test_function.__name__, error))
            print(f"FAIL: {test_function.__name__}: {error}", file=sys.stderr)
    print(f"\n{len(TESTS) - len(failures)} passed, {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
