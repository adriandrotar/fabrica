"""clean: remove the hidden data in a file (GPS location, camera, author, dates) before sharing it.

Photos keep every pixel: their metadata sits in separate blocks of the file, which are dropped without re-encoding
anything. Their colour profile stays, and their rotation is kept, so nothing comes out sideways.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import zipfile
from pathlib import Path

from fabrica.core import ToolError, base_name, batch, collect, produce, run
from fabrica.engines import need
from fabrica.tool import Tool

JPEG = frozenset({".jpg", ".jpeg"})
PNG = frozenset({".png"})
WEBP = frozenset({".webp"})
VIDEO = frozenset({".mp4", ".mov", ".m4v", ".m4a", ".mp3", ".mkv", ".webm"})
PDF = frozenset({".pdf"})
OFFICE = frozenset({".docx", ".xlsx", ".pptx"})
ACCEPTS = JPEG | PNG | WEBP | VIDEO | PDF | OFFICE
TAG = "-clean"
MEDIA_TIMEOUT_S = 2 * 3600

# What the hidden data is, as a person would say it, from the names engines and formats give it.
KINDS = (
    ("GPS location", re.compile(r"gps|location|iso6709", re.I)),
    ("camera or phone", re.compile(r"\bmake\b|\bmodel\b|lens|serial|com\.apple\.quicktime\.(make|model)", re.I)),
    ("author", re.compile(r"author|artist|creator|copyright|lastmodifiedby|company|manager|owner", re.I)),
    ("dates", re.compile(r"date|creation_time|created|modified", re.I)),
    ("an attached video or second image", re.compile(r"^trailer:", re.I)),
)


def kinds_in(names: list[str]) -> list[str]:
    return [kind for kind, pattern in KINDS if any(pattern.search(name) for name in names)]


# ---------- photos, losslessly ----------

def exif_orientation(exif: bytes) -> int:
    """The orientation tag inside an EXIF block (1 when it has none)."""
    tiff = exif[6:]
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return 1
    order = "<" if tiff[:2] == b"II" else ">"
    offset = struct.unpack(order + "I", tiff[4:8])[0]
    if offset + 2 > len(tiff):
        return 1
    count = struct.unpack(order + "H", tiff[offset:offset + 2])[0]
    for i in range(count):
        entry = tiff[offset + 2 + i * 12: offset + 14 + i * 12]
        if len(entry) == 12 and struct.unpack(order + "H", entry[:2])[0] == 0x0112:
            return int(struct.unpack(order + "H", entry[8:10])[0])
    return 1


def orientation_only(orientation: int) -> bytes:
    """A minimal EXIF block holding nothing but the orientation, so a turned photo stays turned."""
    ifd = struct.pack(">H", 1) + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(">I", 0)
    return b"Exif\x00\x00" + b"MM\x00\x2a\x00\x00\x00\x08" + ifd


def clean_jpeg(data: bytes) -> tuple[bytes, list[str]]:
    """Drop EXIF, XMP, IPTC, comments and maker blocks; keep the picture, its colour profile and its rotation."""
    if data[:2] != b"\xff\xd8":
        raise ToolError("not a readable JPEG")
    out, found, orientation, i = bytearray(b"\xff\xd8"), [], 1, 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xDA:  # start of the picture data: everything from here is the image itself
            break
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        segment = data[i:i + 2 + length]
        body = segment[4:]
        # Kept: the tables and frame that make up the picture, JFIF, the colour profile (without it colours
        # shift) and Adobe's block (CMYK photos need it to show the right colours). Every other block goes.
        keep = (marker in (0xDB, 0xDD) or 0xC0 <= marker <= 0xCF
                or (marker == 0xE0 and body.startswith(b"JFIF"))
                or (marker == 0xE2 and body.startswith(b"ICC_PROFILE"))
                or (marker == 0xEE and body.startswith(b"Adobe")))
        if marker == 0xE1 and body.startswith(b"Exif"):
            orientation = exif_orientation(body)
            found += exif_names(body)
        elif marker == 0xE1:
            found += xmp_names(body)
        elif marker == 0xED:
            found += iptc_names(body)
        elif marker == 0xFE:
            found.append("comment")
        if keep:
            out += segment
        i += 2 + length
    if orientation != 1:
        block = orientation_only(orientation)
        out[2:2] = b"\xff\xe1" + struct.pack(">H", len(block) + 2) + block
    # The picture ends at its end-of-image marker (it can't occur inside the picture data: there 0xFF is always
    # followed by 0x00 or a restart marker). Anything after it is extra: a phone's motion-photo video, a second
    # image (MPF, gain maps), each with its own location and dates. It all goes.
    end = data.find(b"\xff\xd9", i)
    picture = data[i:end + 2] if end != -1 else data[i:]
    if end != -1 and len(data) > end + 2 + 16:
        found.append("trailer: attached video or second image")
    return bytes(out) + picture, found


IFD0_TAGS = {0x010F: "make", 0x0110: "model", 0x013B: "artist", 0x8298: "copyright", 0x0132: "datetime",
             0x8825: "gps"}
EXIF_IFD_TAGS = {0x9003: "date original", 0x9004: "date digitized", 0xA433: "lens make", 0xA434: "lens model",
                 0xA431: "camera serial", 0xA430: "camera owner"}


def ifd_tags(tiff: bytes, offset: int, order: str) -> dict[int, int]:
    """An image file directory's tags and their values (for pointers: the offset they point to)."""
    if offset + 2 > len(tiff):
        return {}
    count = struct.unpack(order + "H", tiff[offset:offset + 2])[0]
    tags = {}
    for i in range(min(count, 512)):
        entry = tiff[offset + 2 + i * 12: offset + 14 + i * 12]
        if len(entry) == 12:
            tags[struct.unpack(order + "H", entry[:2])[0]] = struct.unpack(order + "I", entry[8:12])[0]
    return tags


def exif_names(exif: bytes) -> list[str]:
    """What an EXIF block really holds that says who, where or with what: its tags read, not guessed (orientation
    and resolution, which every editor writes, aren't worth mentioning)."""
    tiff = exif[6:] if exif.startswith(b"Exif") else exif
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return []
    order = "<" if tiff[:2] == b"II" else ">"
    first = ifd_tags(tiff, struct.unpack(order + "I", tiff[4:8])[0], order)
    names = [name for tag, name in IFD0_TAGS.items() if tag in first]
    if 0x8769 in first:  # the Exif sub-directory: capture dates, the lens, the camera's serial number
        inner = ifd_tags(tiff, first[0x8769], order)
        names += [name for tag, name in EXIF_IFD_TAGS.items() if tag in inner]
    return names


XMP_SIGNS = ((b"GPS", "gps"), (b"dc:creator", "creator"), (b"tiff:Make", "make"), (b"tiff:Model", "model"),
             (b"CreateDate", "date"), (b"DateCreated", "date"), (b"DateTimeOriginal", "date"),
             (b"dc:rights", "copyright"), (b"photoshop:City", "location"), (b"Iptc4xmpCore:Location", "location"))


def xmp_names(xmp: bytes) -> list[str]:
    return [name for sign, name in XMP_SIGNS if sign in xmp]


IPTC_SIGNS = ((b"\x1c\x02\x50", "author"), (b"\x1c\x02\x74", "copyright"), (b"\x1c\x02\x37", "date created"),
              (b"\x1c\x02\x5a", "location"), (b"\x1c\x02\x5c", "location"), (b"\x1c\x02\x65", "location"))


def iptc_names(iptc: bytes) -> list[str]:
    return [name for sign, name in IPTC_SIGNS if sign in iptc]


PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}


def clean_png(data: bytes) -> tuple[bytes, list[str]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ToolError("not a readable PNG")
    out, found, i = bytearray(data[:8]), [], 8
    while i + 8 <= len(data):
        length, kind = struct.unpack(">I", data[i:i + 4])[0], data[i + 4:i + 8]
        chunk = data[i:i + 12 + length]
        if kind in PNG_DROP:
            body = chunk[8:8 + length]
            if kind == b"tIME":
                found.append("date modified")
            elif kind == b"eXIf":
                found += exif_names(body)
            else:  # a text chunk: its keyword says what it is ("Author", "Creation Time", or XMP inside)
                keyword = body.split(b"\x00")[0].decode("latin-1").lower()
                found += xmp_names(body) if "xmp" in keyword else [keyword] if keyword != "software" else []
        else:
            out += chunk
        i += 12 + length
    return bytes(out), found


def clean_webp(data: bytes) -> tuple[bytes, list[str]]:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ToolError("not a readable WebP")
    out, found, removed, i = bytearray(), [], False, 12
    while i + 8 <= len(data):
        kind, size = data[i:i + 4], struct.unpack("<I", data[i + 4:i + 8])[0]
        chunk = data[i:i + 8 + size + (size & 1)]
        if kind in (b"EXIF", b"XMP "):
            removed = True
            found += exif_names(chunk[8:8 + size]) if kind == b"EXIF" else xmp_names(chunk[8:8 + size])
        else:
            out += chunk
        i += 8 + size + (size & 1)
    if removed:  # the header flags say which extra chunks exist: they're gone now, whatever they held
        start = out.find(b"VP8X")
        if start != -1:
            out[start + 8] &= ~0x0C & 0xFF
    return b"RIFF" + struct.pack("<I", len(out) + 4) + b"WEBP" + bytes(out), found


# ---------- video and sound ----------

def media_tags(src: Path) -> list[str]:
    ffprobe = str(Path(need("ffmpeg")).with_name("ffprobe"))
    result = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json",
                             str(src)], capture_output=True, text=True, check=False)
    try:
        info = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return []
    names = list(info.get("format", {}).get("tags", {}))
    for stream in info.get("streams", []):
        names += [n for n in stream.get("tags", {}) if n not in ("language", "handler_name", "vendor_id")]
    return names


def clean_media(src: Path, out: Path) -> None:
    """Every stream copied as it is (no quality lost), without the file's or the streams' metadata."""
    run([need("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-map", "0",
         "-c", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1", "-fflags", "+bitexact",
         "-flags:v", "+bitexact", "-flags:a", "+bitexact", str(out)], "ffmpeg", MEDIA_TIMEOUT_S)


# ---------- documents ----------

def clean_pdf(src: Path, out: Path) -> list[str]:
    import pikepdf

    with pikepdf.open(src) as pdf:
        pages = len(pdf.pages)
        found = [str(key).lstrip("/") for key in pdf.docinfo]
        if "/Metadata" in pdf.Root:
            found.append("xmp: creator date")
            del pdf.Root.Metadata
        if "/Info" in pdf.trailer:
            del pdf.trailer.Info  # the whole document-info entry, not its fields one by one (that leaves it broken)
        for page in pdf.pages:  # photos placed as JPEGs keep their own EXIF (GPS too) inside the PDF
            images = page.get_images() if hasattr(page, "get_images") else page.images
            for _, image in images.items():
                if image.get("/Filter") == pikepdf.Name.DCTDecode:
                    cleaned, inside = clean_jpeg(image.read_raw_bytes())
                    if inside:
                        found += inside
                        image.write(cleaned, filter=pikepdf.Name.DCTDecode)
        pdf.save(out, fix_metadata_version=False, deterministic_id=True)  # rewritten whole: no old copy left inside
    with pikepdf.open(out) as check:  # a cleaned PDF has to open, with every page, like the original
        if len(check.pages) != pages:
            raise ToolError("the cleaned PDF didn't come out whole")
    return found


# Who wrote or commented, wherever an Office file keeps it: Word's tracked changes and comments, PowerPoint's
# comment authors, Excel's comment authors.
# Only attributes that name a person: a broader pattern would also blank bookmark and style names and break the file.
WORD_PEOPLE = re.compile(rb'(\bw1?\d*:(?:author|initials|userId)=")[^"]*(")')
WORD_PEOPLE_FILES = re.compile(r"^word/(document|comments\w*|people|footnotes|endnotes|header\d*|footer\d*)\.xml$")
POWERPOINT_AUTHORS = re.compile(rb'(\b(?:name|initials|userId)=")[^"]*(")')  # files that list nothing but people
POWERPOINT_AUTHOR_FILES = ("ppt/commentAuthors.xml", "ppt/authors.xml")
EXCEL_AUTHOR = re.compile(rb"(<author>)[^<]*(</author>)")
CUSTOM_VALUE = re.compile(rb"(<vt:[a-z0-9]+>)[^<]*(</vt:[a-z0-9]+>)")
OFFICE_PICTURES = re.compile(r"^(word|ppt|xl)/media/[^/]+\.(jpe?g|png)$", re.I)

OFFICE_FIELDS = re.compile(rb"<(dc:creator|cp:lastModifiedBy|dc:title|dc:subject|cp:keywords|dc:description|"
                           rb"dcterms:created|dcterms:modified|cp:lastPrinted|Company|Manager)(\s[^>]*)?>(.*?)</\1>",
                           re.S)


def clean_office(src: Path, out: Path) -> list[str]:
    """Word, Excel and PowerPoint files: the author, company and dates blanked; the content untouched."""
    found: list[str] = []
    with zipfile.ZipFile(src) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item)
            name = item.filename
            if name in ("docProps/core.xml", "docProps/app.xml"):
                found += [m.group(1).decode() for m in OFFICE_FIELDS.finditer(data) if m.group(3).strip()]
                data = OFFICE_FIELDS.sub(lambda m: b"<" + m.group(1) + (m.group(2) or b"") + b"></" + m.group(1)
                                         + b">", data)
            elif name == "docProps/custom.xml":  # properties a company adds: values blanked, names kept
                if CUSTOM_VALUE.search(data):
                    found.append("custom properties: owner")
                data = CUSTOM_VALUE.sub(rb"\1\2", data)
            elif WORD_PEOPLE_FILES.match(name):
                if WORD_PEOPLE.search(data):
                    found.append("comment author")
                data = WORD_PEOPLE.sub(rb"\1\2", data)
            elif name in POWERPOINT_AUTHOR_FILES:
                if POWERPOINT_AUTHORS.search(data):
                    found.append("comment author")
                data = POWERPOINT_AUTHORS.sub(rb"\1\2", data)
            elif name.startswith("xl/comments") and name.endswith(".xml"):
                if EXCEL_AUTHOR.search(data):
                    found.append("comment author")
                data = EXCEL_AUTHOR.sub(rb"\1\2", data)
            elif OFFICE_PICTURES.match(name):  # pasted photos keep their own GPS, camera and dates
                try:
                    data, inside = (clean_png if name.lower().endswith(".png") else clean_jpeg)(data)
                    found += inside
                except ToolError:
                    pass  # not a picture it can read: left exactly as it was
            target.writestr(item, data)
    return found


# ---------- the tool ----------

def target_for(src: Path, out_dir: Path | None) -> Path:
    return (out_dir or src.parent) / f"{base_name(src, ACCEPTS, lambda p: p.suffix.lower())}{TAG}{src.suffix.lower()}"


def clean(src: Path, out_dir: Path | None) -> tuple[Path, list[str]]:
    suffix = src.suffix.lower()
    found: list[str] = []

    def make(partial: Path) -> None:
        nonlocal found
        if suffix in JPEG | PNG | WEBP:
            cleaner = clean_jpeg if suffix in JPEG else clean_png if suffix in PNG else clean_webp
            data, found = cleaner(src.read_bytes())
            partial.write_bytes(data)
        elif suffix in VIDEO:
            found = media_tags(src)
            clean_media(src, partial)
        elif suffix in PDF:
            found = clean_pdf(src, partial)
        else:
            found = clean_office(src, partial)

    return produce(target_for(src, out_dir), make), kinds_in(found)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="photos, videos, PDFs, Office files, "
                                                                            "and/or folders")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    def done_before(path: Path) -> bool:
        return path.stem.endswith(TAG) or TAG + " (" in path.stem or target_for(path, args.out).exists()

    removed: dict[str, list[str]] = {}

    def work(src: Path) -> Path:
        made, removed[src.name] = clean(src, args.out)
        return made

    selection = collect(args.paths, ACCEPTS, skip=done_before)
    code = batch(selection, work)
    for name, kinds in removed.items():
        print(f"  {name}: removed {', '.join(kinds) if kinds else 'nothing that identifies anyone'}")
    return code


TOOL = Tool(
    name="clean",
    summary="Remove hidden data before sharing",
    example="fabrica clean photo.jpg",
    usage="""examples:
  fabrica clean photo.jpg                photo-clean.jpg: no GPS location, camera or dates; every pixel the same
  fabrica clean ~/Desktop/to-share       every photo, video, PDF and Office file in the folder
  fabrica clean report.docx              the author, company and dates blanked; the document untouched

Photos (JPEG, PNG, WebP) keep every pixel, their colours and their rotation. Videos and sound keep every frame:
only the metadata goes. Each file says what it had. HEIC photos: convert them to JPEG first.""",
    engines=("ffmpeg",),
    models=(),
    arguments=arguments,
    run=main,
)
