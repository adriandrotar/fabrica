"""ocr: make scans and photos of pages searchable, or get their text out."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

import pikepdf

from fabrica.core import ToolError, base_name, batch, collect, produce, run
from fabrica.engines import need
from fabrica.tool import Tool
from fabrica.tools.convert import with_vips

IMAGES = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff"})
PDF = frozenset({".pdf"})
DPI = 300  # what OCR reads best, and what a printed page needs to look sharp
OCR_TIMEOUT_S = 2 * 3600


def has_text(pdf_path: Path) -> bool:
    """Whether a PDF already carries text: fonts on any page, including ones a page inherits from the document's
    page tree and ones inside the drawings (form objects) it places. Then it's searchable as it is. A PDF that
    can't be read here counts as not having text; reading it for OCR then says what's wrong."""
    try:
        with pikepdf.open(pdf_path) as pdf:
            return any(fonts_in(resources_of(page.obj), 0) for page in pdf.pages)
    except (pikepdf.PdfError, pikepdf.PasswordError, OSError):
        return False


def resources_of(node: pikepdf.Object | None) -> pikepdf.Object | None:
    """A page's resources, or the nearest ones up its page tree (a page may inherit them)."""
    for _ in range(64):
        if node is None:
            return None
        resources = node.get("/Resources")
        if resources is not None:
            return resources
        node = node.get("/Parent")
    return None


def fonts_in(resources: pikepdf.Object | None, depth: int) -> bool:
    if resources is None or depth > 8:
        return False
    fonts = resources.get("/Font")
    if fonts is not None and len(fonts) > 0:
        return True
    drawings = resources.get("/XObject")
    if drawings is None:
        return False
    return any(drawing.get("/Subtype") == "/Form" and fonts_in(drawing.get("/Resources"), depth + 1)
               for drawing in (drawings[name] for name in list(drawings.keys())))


def pages_of(src: Path, folder: Path) -> list[Path]:
    """Every page as an upright picture OCR can read: a PDF's pages drawn at 300 dpi, or the photo itself."""
    if src.suffix.lower() not in PDF:
        page = folder / "page-0001.jpg"
        with_vips(src, page)
        return [page]
    header = str(Path(need("vips")).with_name("vipsheader"))
    result = subprocess.run([header, "-f", "n-pages", str(src)], capture_output=True, text=True, check=False)
    count = int(result.stdout.strip()) if result.stdout.strip().isdigit() else 1
    pages = []
    for n in range(count):
        page = folder / f"page-{n + 1:04d}.jpg"
        run([need("vips"), "copy", f"{src}[page={n},dpi={DPI}]", f"{page}[Q=82,background=255]"], "vips",
            OCR_TIMEOUT_S)
        pages.append(page)
    return pages


def recognise(src: Path, out: Path, language: str, as_text: bool) -> None:
    tesseract = need("ocr")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        pages = pages_of(src, work)
        listing = work / "pages.txt"
        listing.write_text("\n".join(str(p) for p in pages) + "\n", encoding="utf-8")
        base = work / "result"
        try:
            run([tesseract, str(listing), str(base), "-l", language, "--dpi", str(DPI), "txt" if as_text else "pdf"],
                "tesseract", OCR_TIMEOUT_S)
        except ToolError as error:
            if any(sign in str(error) for sign in ("Failed loading language", "Error opening data file",
                                                    "Could not initialize tesseract")):
                raise ToolError(f"Tesseract has no {language!r} language installed (brew install tesseract-lang, "
                                "or sudo apt install tesseract-ocr-<language>)") from None
            raise
        made = base.with_suffix(".txt" if as_text else ".pdf")
        shutil.move(made, out)  # a copy when the result goes to another drive, which a rename can't do


def target_for(src: Path, as_text: bool, out_dir: Path | None) -> Path:
    name = base_name(src, IMAGES | PDF, lambda _p: ".txt" if as_text else ".pdf")
    return (out_dir or src.parent) / (f"{name}.txt" if as_text else f"{name}-searchable.pdf")


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="scanned PDFs, photos of pages, folders")
    parser.add_argument("--text", action="store_true", help="the text as a .txt file instead of a searchable PDF")
    parser.add_argument("-l", "--language", default="eng",
                        help="the page's language as Tesseract names it: eng (default), deu, fra, spa, eng+deu…")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    paths = list(args.paths)
    searchable = [p for p in paths if p.is_file() and p.suffix.lower() in PDF and not args.text and has_text(p)]
    for path in searchable:
        print(f"· {path.name} already has text you can search and copy")
    paths = [p for p in paths if p not in searchable]
    if not paths:
        return 0

    def done_before(path: Path) -> bool:
        return path.stem.endswith("-searchable") or target_for(path, args.text, args.out).exists() or (
            path.suffix.lower() in PDF and not args.text and has_text(path))

    selection = collect(paths, IMAGES | PDF, skip=done_before)
    return batch(selection, lambda src: produce(target_for(src, args.text, args.out),
                                                lambda partial: recognise(src, partial, args.language, args.text)))


TOOL = Tool(
    name="ocr",
    summary="Make scans and photos of pages searchable",
    example="fabrica ocr scan.pdf",
    usage="""examples:
  fabrica ocr scan.pdf                   scan-searchable.pdf: looks the same, and its text can be searched and copied
  fabrica ocr receipt.heic               a searchable PDF from a photo of a page
  fabrica ocr ~/Scans --text             the text of every scan in the folder, as .txt files
  fabrica ocr brief.pdf -l deu           a page in German (other languages: brew install tesseract-lang)

A PDF that already has text is left as it is.""",
    engines=("ocr", "vips"),
    models=(),
    arguments=arguments,
    run=main,
)
