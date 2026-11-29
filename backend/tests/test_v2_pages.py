from io import BytesIO
from pathlib import Path
import shutil

import pytest
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.services import v2_pages
from app.services.v2_pages import PageExtractionError, extract_pages
from app.services.v2_upload import stage_upload


_POPPLER = bool(shutil.which("pdftotext") and shutil.which("pdftoppm") and shutil.which("pdfinfo"))
_TESSERACT = bool(shutil.which("tesseract"))


def _scan(text="Fictional marker 42 mg/L"):
    image = Image.new("RGB", (1200, 360), color="white")
    font = ImageFont.load_default(size=54)
    ImageDraw.Draw(image).text((70, 100), text, fill="black", font=font)
    return image


def _pdf(*, digital=True, scanned=False):
    data = BytesIO()
    document = canvas.Canvas(data, pagesize=(600, 180))
    if digital:
        document.drawString(30, 100, "Fictional digital marker 17 mg/L")
        document.showPage()
    if scanned:
        with _scan() as image:
            document.drawImage(ImageReader(image), 0, 0, width=600, height=180)
        document.showPage()
    document.save()
    data.seek(0)
    return data


def _staged_pages(data, tmp_path, *, max_pixels=2_000_000):
    with stage_upload(
        data, tmp_path, max_bytes=500_000, max_pages=6, max_pixels_per_page=max_pixels,
    ) as staged:
        source = staged.path
        result = list(extract_pages(
            source, media_type=staged.media_type, page_count=staged.page_count,
            max_pixels_per_page=max_pixels,
        ))
    assert not source.exists()
    return result


@pytest.mark.skipif(not _POPPLER, reason="Poppler tools are required for local PDF integration")
def test_digital_page_uses_embedded_text_without_raster_or_ocr(tmp_path, monkeypatch):
    def fail_ocr(*args, **kwargs):
        pytest.fail("Embedded text should not call OCR")

    monkeypatch.setattr(v2_pages, "_ocr", fail_ocr)
    page, = _staged_pages(_pdf(), tmp_path)

    assert (page.page_number, page.text_strategy) == (1, "embedded")
    assert "Fictional digital marker 17 mg/L" in page.page_text


@pytest.mark.skipif(not (_POPPLER and _TESSERACT), reason="Poppler and Tesseract are required for local OCR integration")
@pytest.mark.parametrize("mixed", [False, True])
def test_scanned_and_mixed_pdf_pages_are_extracted_locally(tmp_path, mixed):
    pages = _staged_pages(_pdf(digital=mixed, scanned=True), tmp_path)

    assert [(page.page_number, page.text_strategy) for page in pages] == (
        [(1, "embedded"), (2, "ocr")] if mixed else [(1, "ocr")]
    )
    assert "Fictional marker 42" in pages[-1].page_text


@pytest.mark.skipif(not _POPPLER, reason="Poppler tools are required for local PDF integration")
def test_pdf_raster_is_bounded_and_temporary_files_are_cleaned(tmp_path, monkeypatch):
    paths = []

    def observe_ocr(image, max_pixels, timeout):
        paths.append(Path(image.filename))
        assert image.width * image.height <= max_pixels
        assert max(image.size) <= 250
        return "test"

    monkeypatch.setattr(v2_pages, "_ocr", observe_ocr)
    page, = _staged_pages(_pdf(digital=False, scanned=True), tmp_path, max_pixels=62_500)

    assert page.page_text == "test"
    assert paths and not paths[0].exists()


@pytest.mark.skipif(not _TESSERACT, reason="Tesseract is required for local OCR integration")
def test_image_uploads_have_page_evidence_and_recheck_pixel_bound(tmp_path):
    path = tmp_path / "image.tiff"
    with _scan("First marker 17 mg/L") as first, _scan("Second marker 42 mg/L") as second:
        first.save(path, save_all=True, append_images=[second])

    pages = list(extract_pages(path, media_type="image/tiff", page_count=2, max_pixels_per_page=500_000))
    assert [page.page_number for page in pages] == [1, 2]
    assert [page.text_strategy for page in pages] == ["ocr", "ocr"]
    assert "First marker 17" in pages[0].page_text
    assert "Second marker 42" in pages[1].page_text
    with pytest.raises(PageExtractionError, match="too_many_pixels"):
        list(extract_pages(path, media_type="image/tiff", page_count=2, max_pixels_per_page=400_000))
