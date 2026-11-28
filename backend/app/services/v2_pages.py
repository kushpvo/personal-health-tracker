"""Read page evidence from a validated local report, preferring embedded text."""

from collections.abc import Iterator
from dataclasses import dataclass
from math import isqrt
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image
import pytesseract

from app.services.preprocessor import _preprocess_image


_MAX_EMBEDDED_BYTES = 4 * 1024 * 1024
_MAX_RENDER_SIDE = 3000
_IMAGE_MEDIA_TYPES = {"image/jpeg", "image/png", "image/tiff", "image/bmp"}


class PageExtractionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PageEvidence:
    page_number: int
    text_strategy: str
    page_text: str


def _run_poppler(command: list[str], timeout: float, error_code: str) -> None:
    try:
        subprocess.run(
            command, check=True, timeout=timeout,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise PageExtractionError(error_code) from exc


def _read_embedded(path: Path, page: int, target: Path, timeout: float) -> str | None:
    try:
        _run_poppler(
            ["pdftotext", "-f", str(page), "-l", str(page), "-layout",
             "-nopgbrk", "-enc", "UTF-8", str(path), str(target)],
            timeout, "embedded_text_failed",
        )
        with target.open("rb") as data:
            raw_text = data.read(_MAX_EMBEDDED_BYTES + 1)
        if len(raw_text) > _MAX_EMBEDDED_BYTES:
            raise PageExtractionError("embedded_text_too_large")
        value = raw_text.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    except PageExtractionError as exc:
        if exc.code == "embedded_text_failed":
            return None
        raise

    # Blank pages and replacement glyphs alone offer no useful text evidence.
    return value if any(character.isalnum() for character in value) else None


def _ocr(image: Image.Image, max_pixels: int, timeout: float) -> str:
    if image.width * image.height > max_pixels:
        raise PageExtractionError("too_many_pixels")
    try:
        with image.convert("RGB") as rgb:
            bgr = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
        with Image.fromarray(_preprocess_image(bgr)) as processed:
            return pytesseract.image_to_string(
                processed, config="-c preserve_interword_spaces=1", timeout=timeout,
            )
    except (cv2.error, OSError, RuntimeError) as exc:
        raise PageExtractionError("ocr_failed") from exc


def _read_pdf_page(path: Path, page: int, max_pixels: int, timeout: float) -> PageEvidence:
    with TemporaryDirectory(prefix="report-page-") as temporary:
        directory = Path(temporary)
        embedded = _read_embedded(path, page, directory / "embedded.txt", timeout)
        if embedded is not None:
            return PageEvidence(page, "embedded", embedded)

        prefix = directory / "raster"
        max_side = min(isqrt(max_pixels), _MAX_RENDER_SIDE)
        _run_poppler(
            ["pdftoppm", "-f", str(page), "-l", str(page), "-singlefile",
             "-scale-to", str(max_side), "-png", str(path), str(prefix)],
            timeout, "pdf_rasterization_failed",
        )
        try:
            with Image.open(prefix.with_suffix(".png"), formats=("PNG",)) as image:
                return PageEvidence(page, "ocr", _ocr(image, max_pixels, timeout))
        except (OSError, Image.DecompressionBombError) as exc:
            raise PageExtractionError("pdf_rasterization_failed") from exc


def extract_pages(
    path: Path, *, media_type: str, page_count: int, max_pixels_per_page: int, timeout: float = 30,
) -> Iterator[PageEvidence]:
    """Yield numbered evidence using the media type and count from upload validation."""
    if page_count < 1 or max_pixels_per_page < 1 or timeout <= 0:
        raise ValueError("Page count, pixel limit and timeout must be positive.")
    path = path.resolve()
    if media_type == "application/pdf":
        for page in range(1, page_count + 1):
            yield _read_pdf_page(path, page, max_pixels_per_page, timeout)
    elif media_type in _IMAGE_MEDIA_TYPES:
        try:
            # Reopen each frame so a partially consumed iterator owns no open files.
            for page in range(1, page_count + 1):
                with Image.open(path) as image:
                    image.seek(page - 1)
                    evidence = PageEvidence(page, "ocr", _ocr(image, max_pixels_per_page, timeout))
                yield evidence
        except (OSError, EOFError, Image.DecompressionBombError) as exc:
            raise PageExtractionError("invalid_image") from exc
    else:
        raise PageExtractionError("unsupported_media_type")
