"""The text of the students' files: PDFs, notebooks, Markdown and plain text."""

import json
import logging
from collections.abc import Iterable, Iterator
from pathlib import Path

from classroom_grader import GraderError

TEXT_SUFFIXES = (".md", ".txt", ".py")
MAX_FILE_BYTES = 20_000_000
MAX_PDF_PAGES = 50


def require_pdf_reader() -> None:
    """Raise ``GraderError`` unless pypdf, which reads PDFs, is installed."""
    try:
        import pypdf  # noqa: F401
    except ImportError:
        raise GraderError(
            "reading the students' PDFs needs pypdf: run pip install pypdf"
        ) from None


def document_texts(folder: Path, paths: Iterable[str]) -> Iterator[tuple[str, str]]:
    """Yield each document among ``paths``, relative to ``folder``, with its text.

    PDFs (their first 50 pages), notebooks (their cells), Markdown, .txt and
    .py files count. Links, paths leading out of ``folder``, files over 20 MB
    and files that cannot be read are skipped.
    """
    inside = folder.resolve()
    for relative in sorted(paths):
        path = folder / relative
        suffix = path.suffix.casefold()
        if suffix not in (".pdf", ".ipynb", *TEXT_SUFFIXES):
            continue
        try:
            if (
                path.is_symlink()
                or not path.resolve().is_relative_to(inside)
                or path.stat().st_size > MAX_FILE_BYTES
            ):
                continue
            text = _file_text(path, suffix)
        except Exception:  # pypdf and json fail in many ways on a broken file
            continue
        yield relative, text


def _file_text(path: Path, suffix: str) -> str:
    """Return the text of the document ``path``, whose suffix is ``suffix``."""
    if suffix == ".pdf":
        from pypdf import PdfReader

        logging.getLogger("pypdf").setLevel(logging.ERROR)
        pages = PdfReader(path).pages[:MAX_PDF_PAGES]
        return "\n".join(page.extract_text() or "" for page in pages)
    text = path.read_text(encoding="utf-8", errors="replace")
    if suffix != ".ipynb":
        return text
    sources = []
    for cell in json.loads(text).get("cells", []):
        source = cell.get("source", "") if isinstance(cell, dict) else ""
        sources.append("".join(source) if isinstance(source, list) else str(source))
    return "\n".join(sources)
