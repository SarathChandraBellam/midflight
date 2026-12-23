"""Page clean-up and OCR. Every function here is CPU-bound: call it through asyncio.to_thread."""

from __future__ import annotations

import base64
import io
import os
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageDraw

# Tesseract's OpenMP threads make it slower on small machines, and can change
# what it reads from run to run. One thread per page is faster and repeatable.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float


@dataclass
class PageScan:
    image: np.ndarray  # the cleaned-up page, greyscale
    words: list[Word]
    deskew_deg: float


def load_image(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("L"))


def pdf_pages(data: bytes, max_pages: int, dpi: int = 150) -> list[np.ndarray]:
    """Render a PDF's pages to greyscale images."""
    import fitz  # pymupdf

    out = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in list(doc)[:max_pages]:
            pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
            out.append(np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width))
    return out


def deskew(gray: np.ndarray) -> tuple[np.ndarray, float]:
    """Find the tilt from the text lines (the angle that makes rows sharpest) and undo it."""
    inv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    inv = cv2.morphologyEx(inv, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    small = cv2.resize(inv, None, fx=0.5, fy=0.5)
    h, w = small.shape
    best, best_score = 0.0, -1.0
    for ang in np.arange(-3, 3.01, 0.1):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), float(ang), 1)
        score = float(np.var(cv2.warpAffine(small, m, (w, h)).sum(axis=1).astype(np.float64)))
        if score > best_score:
            best, best_score = float(ang), score
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), best, 1)
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=245), best


def scan_page(gray: np.ndarray) -> PageScan:
    """Straighten, denoise, upscale, then read words with their boxes."""
    fixed, angle = deskew(gray)
    fixed = cv2.fastNlMeansDenoising(fixed, None, 12, 7, 21)
    if fixed.shape[1] < 2000:
        fixed = cv2.resize(fixed, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    d = pytesseract.image_to_data(
        fixed, config="--oem 1 --psm 6", output_type=pytesseract.Output.DICT
    )
    words = [
        Word(
            t,
            d["left"][i],
            d["top"][i],
            d["left"][i] + d["width"][i],
            d["top"][i] + d["height"][i],
            float(d["conf"][i]) / 100,
        )
        for i, t in enumerate(d["text"])
        if t.strip()
    ]
    return PageScan(fixed, words, round(angle, 2))


def overlay(scan: PageScan, marks: list[tuple[Word, str]], width: int = 900) -> str:
    """The page with every word box, and marked values (ok / review), as a small JPEG data URL."""
    img = Image.fromarray(scan.image).convert("RGB")
    d = ImageDraw.Draw(img, "RGBA")
    for w in scan.words:
        d.rectangle([w.x0, w.y0, w.x1, w.y1], outline=(40, 110, 255, 150), width=2)
    colors: dict[str, tuple[int, int, int, int]] = {
        "ok": (20, 170, 80, 90),
        "review": (230, 40, 40, 120),
        "fixed": (230, 160, 20, 110),
    }
    for w, status in marks:
        c = colors.get(status, colors["ok"])
        d.rectangle(
            [w.x0 - 3, w.y0 - 3, w.x1 + 3, w.y1 + 3], fill=c, outline=(*c[:3], 255), width=3
        )
    scale = width / img.width
    img = img.resize((width, int(img.height * scale)))
    return to_data_url(img)


def crop(scan: PageScan, words: list[Word], pad: int = 30, width: int = 700) -> str:
    """A strip of the page around some words, for a question."""
    if not words:
        return overlay(scan, [], width)
    y0 = max(0, int(min(w.y0 for w in words)) - pad)
    y1 = min(scan.image.shape[0], int(max(w.y1 for w in words)) + pad)
    img = Image.fromarray(scan.image[y0:y1]).convert("RGB")
    d = ImageDraw.Draw(img, "RGBA")
    for w in words:
        d.rectangle(
            [w.x0 - 3, w.y0 - y0 - 3, w.x1 + 3, w.y1 - y0 + 3], outline=(230, 40, 40, 255), width=3
        )
    scale = width / img.width
    return to_data_url(img.resize((width, max(1, int(img.height * scale)))))


def to_data_url(img: Image.Image, quality: int = 60) -> str:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def words_json(words: list[Word]) -> list[dict[str, Any]]:
    return [w.__dict__ for w in words]
