"""Embed the font of the King Fahd Complex in a Word file.

Helper module without a command line, called by convert_to_docx.py. The reader
then sees the verses in the Complex's own signs without installing anything.
"""

import re
import uuid
from pathlib import Path

FONT_PATH = Path(__file__).resolve().parent.parent / "assets/UthmanicHafs-v-3.0.ttf"
FONT_NAME = "KFGQPC HAFS Uthmanic Script"
STYLE_NAME = "Quran"
# In half points: 16 pt, since the letters are drawn smaller than in body fonts.
FONT_SIZE = 32
# Any fixed key will do; a constant one keeps the output reproducible.
FONT_KEY = uuid.UUID("5c476024-25fb-4190-927a-b9e1a2e8ed2f")
# ECMA-376 Part 4 obscures only the first bytes, with the key in reverse order.
OBSCURED_LENGTH = 32
RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
FONT_TABLE = "word/fontTable.xml"
FONT_TABLE_RELATIONS = "word/_rels/fontTable.xml.rels"
QURAN_STYLE = re.compile(
    rf'(<w:style [^>]*w:styleId="{STYLE_NAME}".*?)(</w:style>)', re.S
)


def obscure_font(font: bytes) -> bytes:
    """Apply the XOR that Word expects of an embedded font."""
    key = FONT_KEY.bytes[::-1]
    head = bytes(
        byte ^ key[index % len(key)]
        for index, byte in enumerate(font[:OBSCURED_LENGTH])
    )
    return head + font[OBSCURED_LENGTH:]


def replace_once(xml: bytes, old: str, new: str) -> bytes:
    """Edit XML that Pandoc wrote, and fail if it is not as expected."""
    text = xml.decode("utf-8")
    if old not in text:
        raise ValueError(f"Cannot embed the verse font: {old!r} was not found.")
    return text.replace(old, new, 1).encode("utf-8")


def embed_quran_font(parts: dict[str, bytes]) -> None:
    """Add the font to the parts of a Word file, and give it to the style."""
    font_entry = (
        f'<w:font w:name="{FONT_NAME}"><w:charset w:val="B2"/>'
        f'<w:embedRegular xmlns:r="{RELATIONSHIPS}" r:id="rId1" '
        f'w:fontKey="{{{str(FONT_KEY).upper()}}}"/></w:font>'
    )
    parts[FONT_TABLE] = replace_once(
        parts[FONT_TABLE], "</w:fonts>", f"{font_entry}</w:fonts>"
    )
    parts[FONT_TABLE_RELATIONS] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
        f'relationships"><Relationship Id="rId1" Type="{RELATIONSHIPS}/font" '
        'Target="fonts/quran.odttf"/></Relationships>'
    ).encode("utf-8")
    parts["word/fonts/quran.odttf"] = obscure_font(FONT_PATH.read_bytes())
    parts["word/settings.xml"] = replace_once(
        parts["word/settings.xml"],
        "<w:embedSystemFonts",
        "<w:embedTrueTypeFonts /><w:embedSystemFonts",
    )
    styles = parts["word/styles.xml"].decode("utf-8")
    properties = (
        f'<w:rPr><w:rFonts w:ascii="{FONT_NAME}" w:hAnsi="{FONT_NAME}" '
        f'w:cs="{FONT_NAME}"/><w:sz w:val="{FONT_SIZE}"/>'
        f'<w:szCs w:val="{FONT_SIZE}"/></w:rPr>'
    )
    styles = QURAN_STYLE.sub(rf"\1{properties}\2", styles)
    parts["word/styles.xml"] = styles.encode("utf-8")
