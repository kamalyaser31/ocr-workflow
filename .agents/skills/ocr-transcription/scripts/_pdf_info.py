"""Report what a PDF holds beyond its page images: links and bookmarks.

Helper module called by pdf_to_images.py --info-only; it changes nothing.
"""

import re
from collections import Counter, defaultdict

WEB_LINK = re.compile(r"^(?:https?://|mailto:)", re.IGNORECASE)
# A longer outline costs more tokens than its deepest levels are worth.
MAX_BOOKMARKS = 150


def collect_links(document, pages: list[int]) -> list[tuple[int, str, str]]:
    """Return (page, printed text, address) for each link the author placed."""
    link_areas = defaultdict(list)
    for page_number, page in enumerate(document, start=1):
        for link in page.get_links():
            address = (link.get("uri") or "").strip()
            if WEB_LINK.match(address):
                link_areas[page_number, address].append(link["from"])
    page_counts = Counter(address for _, address in link_areas)
    # An address on page after page is a header or a converter's advert.
    repeat_limit = max(3, len(document) * 0.3)
    # Text is read for these links alone: PyMuPDF before 1.27.1 crashes on some
    # Arabic pages, so no page is read without need.
    return [
        (
            page_number,
            " ".join(
                " ".join(map(document[page_number - 1].get_textbox, areas)).split()
            ),
            address,
        )
        for (page_number, address), areas in link_areas.items()
        if page_number in pages and page_counts[address] <= repeat_limit
    ]


def has_automatic_titles(bookmarks: list) -> bool:
    """Detect outlines such as "Slide 1, Slide 2" that name no heading."""
    wordings = {re.sub(r"[\W\d_]+", "", title) for _, title, _ in bookmarks}
    return len(bookmarks) > 2 and len(wordings) <= len(bookmarks) * 0.2


def collect_bookmarks(document, pages: list[int]) -> tuple[list, int]:
    """Return useful (level, title, page) bookmarks and how many were cut."""
    selected_pages = set(pages)
    bookmarks = [
        (level, " ".join(title.split()), page_number)
        for level, title, page_number in document.get_toc()
        if page_number in selected_pages and title.strip()
    ]
    if has_automatic_titles(bookmarks):
        return [], 0
    kept = bookmarks
    while len(kept) > MAX_BOOKMARKS and len({level for level, _, _ in kept}) > 1:
        deepest_level = max(level for level, _, _ in kept)
        kept = [bookmark for bookmark in kept if bookmark[0] < deepest_level]
    kept = kept[:MAX_BOOKMARKS]
    return kept, len(bookmarks) - len(kept)


def describe_extras(document, pages: list[int]) -> list[str]:
    """Return printable lines, or none when the PDF holds nothing extra."""
    lines = []
    links = collect_links(document, pages)
    if links:
        lines.append(f"Links ({len(links)}), as page | printed text | address:")
        lines.extend(f"{page} | {text} | {address}" for page, text, address in links)
    bookmarks, omitted_count = collect_bookmarks(document, pages)
    if bookmarks:
        lines.append(f"Bookmarks ({len(bookmarks)}), as level | page | title:")
        lines.extend(f"{level} | {page} | {title}" for level, title, page in bookmarks)
    if omitted_count:
        lines.append(f"Bookmarks left out for length: {omitted_count}")
    return lines
