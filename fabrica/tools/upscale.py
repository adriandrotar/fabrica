"""upscale: make an image 2, 3 or 4 times bigger with AI (Real-ESRGAN), on the computer's own GPU."""
from __future__ import annotations

import argparse
import re
import tempfile
from pathlib import Path

from fabrica.core import ToolError, base_name, batch, collect, produce, run, run_showing
from fabrica.engines import MAC, need
from fabrica.models import MODELS, NOT_HERE, ensure
from fabrica.tool import Tool
from fabrica.tools.convert import IMAGE_QUALITY, orientation, with_vips

PHOTO_MODEL, ART_MODEL = "realesrgan-x4plus", "realesrgan-x4plus-anime"
NATIVE = 4  # the models are made for ×4; ×2 and ×3 are a precise resize of that (the engine's own are broken)
ENGINE_READS = ("jpg", "png", "webp")
FORMATS = ("jpg", "png", "webp")
ACCEPTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".tif", ".tiff", ".gif"})
UPSCALE_TIMEOUT_S = 30 * 60  # a very large image takes minutes; beyond this it's stuck
EARLIER_RESULT = re.compile(r"@[234]x( \(\d+\))?$")
NO_GPU = ("the upscaler needs a GPU it can reach through Vulkan" + ("" if MAC else
          ": sudo apt install libvulkan1 mesa-vulkan-drivers (and your graphics card's driver)"))


def result_format(src: Path, wanted: str | None) -> str:
    """The format asked for, else the original's own when it's a common one, else PNG (lossless)."""
    if wanted:
        return wanted
    own = src.suffix.lower().lstrip(".").replace("jpeg", "jpg")
    return own if own in FORMATS else "png"


def target_for(src: Path, scale: int, wanted: str | None, out_dir: Path | None) -> Path:
    def suffix(path: Path) -> str:
        return "." + result_format(path, wanted)

    return (out_dir or src.parent) / f"{base_name(src, ACCEPTS, suffix)}@{scale}x{suffix(src)}"


def engine() -> tuple[Path, Path]:
    """The upscaler program and its models folder, downloaded the first time."""
    if "upscaler" in NOT_HERE:
        raise ToolError(f"upscaling isn't available on this computer: {NOT_HERE['upscaler']}")
    folder = ensure(MODELS["upscaler"])
    return folder / "realesrgan-ncnn-vulkan", folder / "models"


def enlarge(src: Path, out: Path, art: bool) -> None:
    """×4 with the engine, from an upright image it can read."""
    program, models = engine()
    command = [str(program), "-i", str(src), "-o", str(out), "-m", str(models), "-n", ART_MODEL if art else PHOTO_MODEL,
               "-s", str(NATIVE), "-f", out.suffix.lstrip(".")]
    try:
        run_showing(command, "upscaling", UPSCALE_TIMEOUT_S, engine_percent)
    except ToolError as error:
        if re.search(r"vulkan|vkcreate|gpu", str(error), re.I):  # ncnn's ways of saying it found no usable GPU
            raise ToolError(NO_GPU) from None
        raise


def engine_percent(line: str) -> float | None:
    """The upscaler prints its progress as "37.50%"."""
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)%\s*", line)
    return float(found.group(1)) if found else None


def upscale(src: Path, scale: int, art: bool, wanted: str | None, out_dir: Path | None) -> Path:
    fmt = result_format(src, wanted)

    def make(partial: Path) -> None:
        with tempfile.TemporaryDirectory() as folder:
            readable = src
            # The engine reads only JPG, PNG and WebP and ignores a phone's orientation tag (the result would be
            # sideways), so anything else goes through an upright PNG first.
            if src.suffix.lower().lstrip(".").replace("jpeg", "jpg") not in ENGINE_READS or orientation(src) != 1:
                readable = Path(folder) / "upright.png"
                with_vips(src, readable)
            if scale == NATIVE:
                enlarge(readable, partial, art)
                return
            big = Path(folder) / "x4.png"
            enlarge(readable, big, art)
            options = IMAGE_QUALITY.get(fmt, "")
            run([need("vips"), "resize", str(big), f"{partial}{options}", str(scale / NATIVE)], "vips",
                UPSCALE_TIMEOUT_S)

    return produce(target_for(src, scale, wanted, out_dir), make)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="images and/or folders")
    parser.add_argument("-s", "--scale", type=int, choices=(2, 3, 4), default=4, help="how many times bigger (4)")
    parser.add_argument("--art", action="store_true", help="the model for drawings, anime and illustrations")
    parser.add_argument("-f", "--format", choices=FORMATS, help="the result's format")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    def done_before(path: Path) -> bool:  # in a folder: our own results, and images already upscaled this way
        made = target_for(path, args.scale, args.format, args.out)
        return bool(EARLIER_RESULT.search(path.stem)) or made.exists()

    selection = collect(args.paths, ACCEPTS, skip=done_before)
    return batch(selection, lambda src: upscale(src, args.scale, args.art, args.format, args.out))


TOOL = Tool(
    name="upscale",
    summary="Make an image bigger and sharper with AI",
    example="fabrica upscale photo.jpg",
    usage="""examples:
  fabrica upscale photo.jpg              photo@4x.jpg next to it
  fabrica upscale photo.heic -s 2        photo@2x.png, twice the size
  fabrica upscale ~/Desktop/art --art    every image in the folder, with the model made for drawings and anime
  fabrica upscale shot.png -f jpg        choose the result's format: jpg, png or webp

The upscaler (Real-ESRGAN, 50 MB) downloads the first time. In a folder, earlier results and images already
upscaled the same way are skipped.""",
    engines=("vips",),
    models=("upscaler",),
    arguments=arguments,
    run=main,
)
