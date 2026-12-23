"""The document pipeline: scanned financial reports in, checked numbers out.

Needs the `documents` extra and the tesseract-ocr system package. Without
them the tools aren't added and the rest of midflight works as before.
"""

from __future__ import annotations

import importlib.util
import logging
import shutil

from fastmcp import FastMCP

from midflight.config import Settings
from midflight.tasks.log import TaskLog

logger = logging.getLogger("midflight")

_MODULES = ("cv2", "numpy", "PIL", "pytesseract", "fitz")


def documents_available() -> bool:
    """True when the OCR packages and the tesseract program are installed."""
    have = all(importlib.util.find_spec(m) is not None for m in _MODULES)
    return have and shutil.which("tesseract") is not None


def register_documents(mcp: FastMCP, log: TaskLog, settings: Settings) -> None:
    """Add extract_financials, get_report and list_reports, when OCR is installed."""
    if not documents_available():
        logger.info("Document tools are off: install the documents extra and tesseract-ocr.")
        return
    from midflight.docs.pipeline import register_pipeline

    register_pipeline(mcp, log, settings)
