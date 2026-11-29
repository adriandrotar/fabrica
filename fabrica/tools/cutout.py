"""cutout: remove an image's background, leaving the subject on transparency (PNG)."""
from __future__ import annotations

import argparse
import io
import os
import tempfile
from pathlib import Path
from typing import Any

from fabrica.core import ToolError, base_name, batch, collect, produce
from fabrica.engines import MAC, need
from fabrica.models import cache
from fabrica.tool import Tool
from fabrica.tools.convert import orientation, with_vips

ACCEPTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".avif"})
TAG = "-cutout"
REMBG_MODEL = "isnet-general-use"  # rembg's general-purpose model: people, pets, products, objects


def target_for(src: Path, out_dir: Path | None) -> Path:
    return (out_dir or src.parent) / f"{base_name(src, ACCEPTS, lambda _p: '.png')}{TAG}.png"


def with_vision(src: Path, out: Path, crop: bool) -> None:
    """Apple's Vision, the engine behind Finder's own Remove Background: fast, on the Mac's Neural Engine."""
    import Foundation
    import Quartz
    import Vision

    url = Foundation.NSURL.fileURLWithPath_(str(src))
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    request = Vision.VNGenerateForegroundInstanceMaskRequest.alloc().init()
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise ToolError(f"Vision couldn't read the image: {error.localizedDescription() if error else 'unknown'}")
    results = request.results()
    if not results:
        raise ToolError("no clear subject found to cut out")
    found = results[0]
    buffer, error = found.generateMaskedImageOfInstances_fromRequestHandler_croppedToInstancesExtent_error_(
        found.allInstances(), handler, crop, None)
    if buffer is None:
        raise ToolError(f"Vision couldn't cut it out: {error.localizedDescription() if error else 'unknown'}")
    image = Quartz.CIImage.imageWithCVPixelBuffer_(buffer)
    srgb = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)
    no_options = Foundation.NSDictionary.dictionary()  # PyObjC turns {} into an invalid argument here
    written, error = Quartz.CIContext.context().writePNGRepresentationOfImage_toURL_format_colorSpace_options_error_(
        image, Foundation.NSURL.fileURLWithPath_(str(out)), Quartz.kCIFormatRGBA8, srgb, no_options, None)
    if not written:
        raise ToolError(f"couldn't save the PNG: {error.localizedDescription() if error else 'unknown'}")


SESSIONS: dict[str, Any] = {}


def with_rembg(src: Path, out: Path, crop: bool) -> None:
    """rembg (an open model, run on the CPU). Its model downloads into Fabrica's cache the first time."""
    os.environ.setdefault("U2NET_HOME", str(cache() / "rembg"))
    from PIL import Image
    from rembg import new_session, remove

    if REMBG_MODEL not in SESSIONS:
        SESSIONS[REMBG_MODEL] = new_session(REMBG_MODEL)
    with tempfile.TemporaryDirectory() as folder:
        upright = Path(folder) / "upright.png"  # any format libvips reads (HEIC too), turned as the camera meant it
        with_vips(src, upright)
        with Image.open(upright) as opened:
            picture = opened.convert("RGB")
    lifted = remove(picture, session=SESSIONS[REMBG_MODEL])
    assert isinstance(lifted, Image.Image)
    box = lifted.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if box is None:
        raise ToolError("no clear subject found to cut out")
    buffer = io.BytesIO()
    (lifted.crop(box) if crop else lifted).save(buffer, "PNG")
    out.write_bytes(buffer.getvalue())


def cutout(src: Path, crop: bool, out_dir: Path | None) -> Path:
    if not MAC:
        return produce(target_for(src, out_dir), lambda partial: with_rembg(src, partial, crop))

    def lift_upright(partial: Path) -> None:
        if orientation(src) == 1:
            with_vision(src, partial, crop)
            return
        with tempfile.TemporaryDirectory() as folder:  # a phone photo stored on its side: turned upright first
            upright = Path(folder) / "upright.png"
            with_vips(src, upright)
            with_vision(upright, partial, crop)

    return produce(target_for(src, out_dir), lift_upright)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="images and/or folders")
    parser.add_argument("--crop", action="store_true", help="trim the result to the subject")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    need("subject")

    def done_before(path: Path) -> bool:  # in a folder: our own results, and images already cut out
        return path.stem.endswith(TAG) or TAG + " (" in path.stem or target_for(path, args.out).exists()

    selection = collect(args.paths, ACCEPTS, skip=done_before)
    return batch(selection, lambda src: cutout(src, args.crop, args.out))


TOOL = Tool(
    name="cutout",
    summary="Remove the background behind a subject",
    example="fabrica cutout photo.jpg",
    usage="""examples:
  fabrica cutout photo.jpg               photo-cutout.png next to it, on transparency
  fabrica cutout ~/Desktop/products      every image in the folder
  fabrica cutout photo.heic --crop       trimmed to the subject instead of the full picture

Works best on a clear subject: a person, a pet, a product. A picture with no subject (a landscape) is reported, not
guessed at. On a Mac it uses Apple's Vision, the engine behind Finder's own Remove Background; on Linux, rembg.""",
    engines=("subject",) if MAC else ("subject", "vips"),
    models=(),
    arguments=arguments,
    run=main,
)
