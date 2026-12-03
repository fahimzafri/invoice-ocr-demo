"""File -> page images (+ text layer when the PDF has one)."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF
from PIL import Image, ImageOps

MAX_SIDE = 2000  # px; enough for small Japanese glyphs, keeps image tokens bounded
PDF_DPI = 200


@dataclass
class Page:
    jpeg: bytes
    text: Optional[str]  # PDF text layer, None for scans


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _to_jpeg(img: Image.Image) -> bytes:
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def load_pages(data: bytes, suffix: str) -> list[Page]:
    suffix = suffix.lower()
    if suffix == ".pdf":
        pages = []
        with fitz.open(stream=data, filetype="pdf") as doc:
            for page in doc:
                pix = page.get_pixmap(dpi=PDF_DPI)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                text = page.get_text().strip() or None
                pages.append(Page(jpeg=_to_jpeg(img), text=text))
        return pages
    with Image.open(io.BytesIO(data)) as img:
        return [Page(jpeg=_to_jpeg(img), text=None)]


def pdf_text(path: Path) -> Optional[str]:
    """The embedded text layer of a digital PDF (None for scans / images). Cheap: no rendering."""
    if path.suffix.lower() != ".pdf":
        return None
    with fitz.open(path) as doc:
        text = "".join(page.get_text() for page in doc).strip()
    return text or None


def page_count(path: Path) -> int:
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as doc:
            return doc.page_count
    return 1
