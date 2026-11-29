"""compress: make a video, image or PDF fit under a size, as good as it can look at that size."""
from __future__ import annotations

import argparse
import io
import json
import math
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from fabrica.core import ToolError, base_name, batch, collect, produce, run, run_showing
from fabrica.engines import need
from fabrica.tool import Tool
from fabrica.tools.convert import with_vips

VIDEO = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"})
IMAGES = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".avif", ".tif", ".tiff"})
PDF = frozenset({".pdf"})
ACCEPTS = VIDEO | IMAGES | PDF
SIZE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(kb|k|mb|m|gb|g)?\s*$", re.I)
HEIGHTS = (2160, 1440, 1080, 720, 540, 480, 360, 240)
MIN_BITS_PER_PIXEL = 0.02  # below this H.264 smears: a smaller picture that stays sharp looks better
VIDEO_TIMEOUT_S, IMAGE_TIMEOUT_S = 4 * 3600, 5 * 60
EARLIER_RESULT = re.compile(r"-\d+(?:\.\d+)?(?:KB|MB|GB)( \(\d+\))?$")


def parse_size(text: str) -> int:
    """"25MB", "500 KB", "1.5GB" → bytes (decimal, so the result also fits a limit meant in MiB)."""
    found = SIZE.match(text)
    if not found:
        raise ToolError(f"not a size: {text!r} (try 25MB, 500KB or 1.5GB)")
    number = float(found.group(1).replace(",", "."))
    unit = (found.group(2) or "mb").lower()[0]
    return int(number * {"k": 1_000, "m": 1_000_000, "g": 1_000_000_000}[unit])


def label(size: int) -> str:
    for unit, scale in (("GB", 1_000_000_000), ("MB", 1_000_000), ("KB", 1_000)):
        if size >= scale:
            value = size / scale
            return f"{value:.1f}".rstrip("0").rstrip(".") + unit
    return f"{size}B"


def result_suffix(src: Path) -> str:
    """Video becomes MP4, a PDF stays one, an image becomes PNG if it has transparency and JPEG if not."""
    suffix = src.suffix.lower()
    if suffix in VIDEO or suffix in PDF:
        return ".mp4" if suffix in VIDEO else ".pdf"
    try:
        return ".png" if has_alpha(src) else ".jpg"
    except ToolError:  # no libvips: this image can't be compressed anyway, and it mustn't hold up a video
        return ".jpg"


def target_for(src: Path, size: int, out_dir: Path | None) -> Path:
    return (out_dir or src.parent) / f"{base_name(src, ACCEPTS, result_suffix)}-{label(size)}{result_suffix(src)}"


# ---------- video ----------

def probe(src: Path) -> tuple[float, int, int, float, bool]:
    """Duration in seconds, width, height, frames per second, and whether it has sound."""
    ffprobe = str(Path(need("ffmpeg")).with_name("ffprobe"))
    result = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                             "format=duration:stream=codec_type,width,height,avg_frame_rate:stream_side_data=rotation",
                             "-of", "json", str(src)], capture_output=True, text=True, check=False)
    try:
        info = json.loads(result.stdout)
        video = next(s for s in info["streams"] if s.get("codec_type") == "video")
        top, _, bottom = str(video.get("avg_frame_rate", "30/1")).partition("/")
        fps = float(top) / float(bottom or 1) if float(bottom or 1) else 30.0
        sound = any(s.get("codec_type") == "audio" for s in info["streams"])
        width, height = int(video["width"]), int(video["height"])
        if any(abs(int(d.get("rotation", 0))) in (90, 270) for d in video.get("side_data_list", [])):
            width, height = height, width  # a phone's portrait video is stored on its side; FFmpeg turns it upright
        seconds = float(info["format"]["duration"])
        if seconds <= 0:
            raise ValueError("no duration")
        return seconds, width, height, fps or 30.0, sound
    except (ValueError, KeyError, StopIteration, json.JSONDecodeError):
        raise ToolError("couldn't read the video (is it damaged?)") from None


def video_plan(size: int, seconds: float, width: int, height: int, fps: float, sound: bool) -> tuple[int, int, int]:
    """(video kbit/s, audio kbit/s, height) that fit `size`: the biggest picture that stays sharp at that rate."""
    total_kbps = size * 8 * 0.96 / seconds / 1000  # 4% for the container and the encoder's aim
    audio = 0 if not sound else 128 if total_kbps > 1500 else 96 if total_kbps > 600 else 64
    video = int(total_kbps - audio)
    if video < 80:
        raise ToolError(f"{seconds / 60:.0f} minutes of video can't look like anything in {label(size)}: "
                        "choose a bigger size")
    chosen = min(height, HEIGHTS[-1])
    for candidate in [h for h in HEIGHTS if h <= height] or [height]:
        pixels = candidate * candidate * width / height
        if video * 1000 / (pixels * fps) >= MIN_BITS_PER_PIXEL:
            chosen = candidate
            break
    return video, audio, chosen


def squeeze_video(src: Path, out: Path, size: int) -> None:
    seconds, width, height, fps, sound = probe(src)
    video, audio, new_height = video_plan(size, seconds, width, height, fps, sound)
    ffmpeg = need("ffmpeg")
    with tempfile.TemporaryDirectory() as folder:
        log = str(Path(folder) / "pass")
        for attempt in range(3):  # x264 can overshoot a little: aim lower and go again
            rate = int(video * (0.92 ** attempt))
            common = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                      "-vf", f"scale=-2:{new_height}" if new_height < height else "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                      "-c:v", "libx264", "-preset", "medium", "-b:v", f"{rate}k", "-pix_fmt", "yuv420p",
                      "-passlogfile", log]
            progress = ["-progress", "pipe:1", "-nostats"]

            def done(line: str) -> float | None:  # ffmpeg's "out_time_us=…" as a share of the video
                return int(line[12:]) / 1e6 / seconds * 100 if line.startswith("out_time_us=") and \
                    line[12:].strip().isdigit() else None

            run_showing([*common, *progress, "-pass", "1", "-an", "-f", "mp4", "/dev/null"],
                        "compressing, pass 1 of 2", VIDEO_TIMEOUT_S, done)
            sound_args = ["-c:a", "aac", "-b:a", f"{audio}k"] if sound else ["-an"]
            run_showing([*common, *progress, "-pass", "2", *sound_args, "-movflags", "+faststart", str(out)],
                        "compressing, pass 2 of 2", VIDEO_TIMEOUT_S, done)
            if out.stat().st_size <= size:
                return
        raise ToolError(f"couldn't get it under {label(size)} (closest: {label(out.stat().st_size)})")


# ---------- images ----------

def has_alpha(src: Path) -> bool:
    """Transparency: two bands (grey + alpha), or four that aren't CMYK (a print-ready JPEG has four, no alpha)."""
    header = str(Path(need("vips")).with_name("vipsheader"))

    def field(name: str) -> str:
        return subprocess.run([header, "-f", name, str(src)], capture_output=True, text=True, check=False).stdout

    bands = field("bands").strip()
    return bands == "2" or (bands == "4" and "cmyk" not in field("interpretation").lower())


def squeeze_image(src: Path, out: Path, size: int) -> None:
    """The best quality that fits; if even low quality doesn't, a smaller picture at good quality."""
    vips = need("vips")
    alpha = out.suffix == ".png"
    with tempfile.TemporaryDirectory() as folder:
        upright = Path(folder) / "upright.png"
        with_vips(src, upright)  # turned as the camera meant it, whatever the format
        scale = 1.0
        for _ in range(6):
            source = upright
            if scale < 1.0:
                source = Path(folder) / f"scaled-{scale:.3f}.png"
                run([vips, "resize", str(upright), str(source), f"{scale:.4f}"], "vips", IMAGE_TIMEOUT_S)

            def save(quality: int, source: Path = source) -> int:
                options = f"[palette,Q={quality},effort=7,strip]" if alpha else \
                    f"[Q={quality},optimize_coding,strip,background=255]"
                run([vips, "copy", str(source), f"{out}{options}"], "vips", IMAGE_TIMEOUT_S)
                return out.stat().st_size

            best = search(save, size, 35, 92)
            if best is not None:
                save(best)
                return
            smallest = save(35)
            scale *= max(0.35, math.sqrt(size / smallest) * 0.95)
        raise ToolError(f"couldn't get it under {label(size)} without ruining it: choose a bigger size")


def search(save: Callable[[int], int], size: int, low: int, high: int) -> int | None:
    """The highest quality whose result fits under `size`, by halving; None if even `low` doesn't fit."""
    if save(low) > size:
        return None
    best = low
    while low <= high:
        middle = (low + high) // 2
        if save(middle) <= size:
            best, low = middle, middle + 1
        else:
            high = middle - 1
    return best


# ---------- PDF ----------

LADDER = ((2400, 85), (2000, 80), (1600, 75), (1300, 70), (1100, 62), (900, 55), (700, 50), (550, 45))


def squeeze_pdf(src: Path, out: Path, size: int) -> None:
    """Only the pictures inside are made smaller (text and drawings stay sharp), step by step until it fits."""
    import pikepdf

    for longest, quality in LADDER:
        with pikepdf.open(src) as pdf:
            for page in pdf.pages:
                # get_images also finds pictures drawn inside form objects; older pikepdf only has .images
                found = page.get_images() if hasattr(page, "get_images") else page.images
                for _, raw in found.items():
                    shrink_picture(raw, longest, quality)
            pdf.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        if out.stat().st_size <= size:
            return
    raise ToolError(f"couldn't get it under {label(size)} (closest: {label(out.stat().st_size)}); it's mostly "
                    "text or drawings, which stay as they are")


def shrink_picture(raw: object, longest: int, quality: int) -> None:
    """One picture in a PDF as a smaller JPEG; pictures it can't safely redo (masks, CMYK, 1-bit) stay as they are."""
    import pikepdf as pk
    from PIL import Image

    assert isinstance(raw, pk.Stream)
    if raw.get("/ImageMask") or raw.get("/BitsPerComponent", 8) != 8:
        return
    try:
        picture = pk.PdfImage(raw).as_pil_image()
    except (pk.PdfError, NotImplementedError, ValueError, OSError):
        return
    if picture.mode not in ("RGB", "L"):
        return
    width, height = picture.size
    if max(width, height) > longest:
        ratio = longest / max(width, height)
        picture = picture.resize((max(1, int(width * ratio)), max(1, int(height * ratio))), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=quality, optimize=True)
    data = buffer.getvalue()
    if len(data) >= len(raw.read_raw_bytes()):
        return  # already smaller than this would be
    raw.write(data, filter=pk.Name.DCTDecode)
    raw.Width, raw.Height = picture.size
    raw.ColorSpace = pk.Name.DeviceRGB if picture.mode == "RGB" else pk.Name.DeviceGray
    raw.BitsPerComponent = 8
    for key in ("/DecodeParms", "/Decode", "/SMaskInData"):
        if key in raw:
            del raw[key]


# ---------- the tool ----------

def compress(src: Path, size: int, out_dir: Path | None) -> Path:
    suffix = src.suffix.lower()
    squeeze = squeeze_video if suffix in VIDEO else squeeze_pdf if suffix in PDF else squeeze_image
    return produce(target_for(src, size, out_dir), lambda partial: squeeze(src, partial, size))


def split(items: list[str], to: str | None) -> tuple[list[Path], int]:
    """The files and the size from `compress A B 25MB` (the last word is the size), or --to."""
    if to is not None:
        return [Path(item) for item in items], parse_size(to)
    if len(items) < 2 or not SIZE.match(items[-1]) or Path(items[-1]).exists():
        raise ToolError("say the size to fit under, for example: fabrica compress clip.mov 25MB")
    return [Path(item) for item in items[:-1]], parse_size(items[-1])


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("items", nargs="+", metavar="FILE", help="videos, images, PDFs and/or folders, then the size")
    parser.add_argument("--to", metavar="SIZE", help="the size, said outright (25MB, 500KB)")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    paths, size = split(args.items, args.to)
    small = [p for p in paths if p.is_file() and p.suffix.lower() in ACCEPTS and p.stat().st_size <= size]
    for path in small:
        print(f"· {path.name} is already under {label(size)}")
    paths = [p for p in paths if p not in small]
    if not paths:
        return 0

    def done_before(path: Path) -> bool:  # in a folder: earlier results, files already small enough, ones done
        return bool(EARLIER_RESULT.search(path.stem)) or path.stat().st_size <= size or \
            target_for(path, size, args.out).exists()

    selection = collect(paths, ACCEPTS, skip=done_before)
    return batch(selection, lambda src: compress(src, size, args.out))


TOOL = Tool(
    name="compress",
    summary="Fit a video, image or PDF under a size",
    example="fabrica compress clip.mov 25MB",
    usage="""examples:
  fabrica compress clip.mov 25MB         clip-25MB.mp4: small enough for email, as sharp as that size allows
  fabrica compress *.heic 2MB            photos under 2 MB each, as JPEGs
  fabrica compress scan.pdf 5MB          the pictures inside made smaller; text stays sharp
  fabrica compress ~/Desktop/share 10MB  everything in the folder that's bigger than 10 MB

Video is encoded twice to land just under the size, and made smaller in pixels only when that looks better than
blurry. Images keep transparency (as PNG) or become JPEG. A file already under the size is left as it is.""",
    engines=("ffmpeg", "vips"),
    models=(),
    arguments=arguments,
    run=main,
)
