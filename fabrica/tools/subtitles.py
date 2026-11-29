"""subtitles: captions for a video, timed to the words: as an .srt file, or burned into the picture."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fabrica.core import ToolError, base_name, batch, collect, produce, run
from fabrica.engines import MAC, need
from fabrica.speech import Segment, listen_by_word
from fabrica.tool import Tool
from fabrica.tools.transcribe import words_from

VIDEO = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"})
AUDIO = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus"})
LINE = 42  # characters a line, the broadcast standard for a landscape picture
MAX_MS, GAP_MS, MIN_MS, HOLD_MS = 6000, 700, 800, 400
SENTENCE_END = re.compile(r"[.!?…。]['\"”)]?$")
VIDEO_TIMEOUT_S = 4 * 3600


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    lines: tuple[str, ...]


def cues(words: list[Segment], line: int) -> list[Cue]:
    """Words grouped into captions a viewer can read: at most two lines of `line` characters and six seconds each,
    a new caption at the end of a sentence or a pause, each shown a moment after its last word."""
    groups: list[list[Segment]] = []
    for word in words:
        current = groups[-1] if groups else None
        if current is None:
            groups.append([word])
            continue
        text = " ".join(w.text for w in [*current, word])
        if len(text) > 2 * line:
            # Full: break where a person would pause, at the last comma in its second half, if there is one.
            clause = [i for i, w in enumerate(current[:-1]) if w.text.endswith((",", ";", ":"))
                      and i >= len(current) // 2]
            if clause:
                groups[-1], tail = current[:clause[-1] + 1], current[clause[-1] + 1:]
                groups.append([*tail, word])
            else:
                groups.append([word])
        elif (word.end_ms - current[0].start_ms > MAX_MS or word.start_ms - current[-1].end_ms > GAP_MS
                or (SENTENCE_END.search(current[-1].text) and len(" ".join(w.text for w in current)) >= 10)):
            groups.append([word])
        else:
            current.append(word)
    result = []
    for i, group in enumerate(groups):
        start = group[0].start_ms
        following = groups[i + 1][0].start_ms if i + 1 < len(groups) else group[-1].end_ms + HOLD_MS
        end = min(max(group[-1].end_ms + HOLD_MS, start + MIN_MS), following)
        result.append(Cue(start, max(end, start + 1), wrap(" ".join(w.text for w in group), line)))
    return result


def wrap(text: str, line: int) -> tuple[str, ...]:
    """One line if it fits; else two, broken at the space nearest the middle so they look balanced."""
    if len(text) <= line:
        return (text,)
    spaces = [i for i, c in enumerate(text) if c == " "]
    if not spaces:
        return (text,)
    middle = min(spaces, key=lambda i: abs(i - len(text) / 2))
    return text[:middle], text[middle + 1:]


def srt_time(ms: int) -> str:
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    return f"{hours:02d}:{minutes:02d}:{rest // 1000:02d},{rest % 1000:03d}"


def as_srt(captions: list[Cue]) -> str:
    return "\n\n".join(f"{n}\n{srt_time(c.start_ms)} --> {srt_time(c.end_ms)}\n" + "\n".join(c.lines)
                       for n, c in enumerate(captions, start=1)) + "\n"


# ---------- burning them in ----------

FONTS = ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")


def font(size: int) -> object:
    from PIL import ImageFont

    for path in FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def frame_size(video: Path) -> tuple[int, int]:
    ffprobe = str(Path(need("ffmpeg")).with_name("ffprobe"))
    result = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                             "stream=width,height:stream_side_data=rotation", "-of", "json", str(video)],
                            capture_output=True, text=True, check=False)
    try:
        stream = json.loads(result.stdout)["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError):
        raise ToolError("couldn't read the video (is it damaged, or only sound?)") from None
    turned = any(abs(int(d.get("rotation", 0))) in (90, 270) for d in stream.get("side_data_list", []))
    return (height, width) if turned else (width, height)  # a phone's portrait video is stored on its side


@dataclass(frozen=True)
class Style:
    size: int  # font size in pixels
    line: int  # characters a line that fit the picture
    band: tuple[int, int, int]  # the strip the captions are drawn in: top y, width, height


def style_for(width: int, height: int) -> Style:
    """Captions sized to the picture: about 5% of a landscape frame's height; bigger, fewer words a line, for a
    vertical (Reels, Shorts, TikTok) one."""
    size = round(height * 0.05) if width >= height else round(width * 0.07)
    line = max(12, min(LINE, int(width * 0.86 / (size * 0.56))))
    band_height = int(size * 1.28 * 2 + size * 1.2)
    top = height - band_height - int(height * (0.05 if width >= height else 0.16))  # vertical: above the app's UI
    return Style(size, line, (top, width, band_height))


def draw(cue: Cue | None, style: Style, out: Path) -> None:
    """One caption as a transparent strip the width of the picture: white bold text on a soft dark box."""
    from PIL import Image, ImageDraw, ImageFont

    _, width, height = style.band
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if cue is not None:
        face = font(style.size)
        assert isinstance(face, ImageFont.FreeTypeFont | ImageFont.ImageFont)
        pen = ImageDraw.Draw(image)
        pad_x, pad_y, leading = style.size * 0.55, style.size * 0.32, style.size * 1.28
        whole = " ".join(cue.lines)
        lines = (whole,) if pen.textlength(whole, font=face) <= width * 0.86 else cue.lines  # measured, not guessed
        widths = [pen.textlength(text, font=face) for text in lines]
        box_w, box_h = max(widths) + 2 * pad_x, leading * len(lines) + 2 * pad_y - (leading - style.size)
        left, top = (width - box_w) / 2, height - box_h
        pen.rounded_rectangle((left, top, left + box_w, height), radius=style.size * 0.3, fill=(0, 0, 0, 168))
        for i, (text, text_w) in enumerate(zip(lines, widths, strict=True)):
            pen.text(((width - text_w) / 2, top + pad_y + i * leading), text, font=face, fill=(255, 255, 255, 255),
                     anchor="la")
    image.save(out)


def burn(video: Path, captions: list[Cue], style: Style, out: Path) -> None:
    """Each caption as an image, shown for its time over the video in one pass. Works with any FFmpeg, also one
    built without subtitle rendering (Homebrew's)."""
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        draw(None, style, work / "blank.png")
        lines, clock = ["ffconcat version 1.0"], 0
        for n, cue in enumerate(captions):
            if cue.start_ms > clock:
                lines += ["file blank.png", f"duration {(cue.start_ms - clock) / 1000:.3f}"]
            draw(cue, style, work / f"cue{n}.png")
            lines += [f"file cue{n}.png", f"duration {(cue.end_ms - cue.start_ms) / 1000:.3f}"]
            clock = cue.end_ms
        lines += ["file blank.png", "duration 1", "file blank.png"]  # the last entry is shown, not timed
        (work / "captions.ffconcat").write_text("\n".join(lines) + "\n", encoding="utf-8")
        top = style.band[0]
        run([need("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
             "-f", "concat", "-safe", "0", "-i", str(work / "captions.ffconcat"),
             # Even width and height (H.264 needs them; screen recordings often aren't), and the sound as AAC,
             # because an AVI's or WebM's sound often can't go into an MP4 as it is.
             "-filter_complex", f"[1:v]format=rgba[c];[0:v][c]overlay=0:{top}:eof_action=pass:format=auto,"
                               "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[v]",
             "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
             "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", str(out)], "ffmpeg", VIDEO_TIMEOUT_S)


# ---------- the tool ----------

def target_for(src: Path, burned: bool, out_dir: Path | None) -> Path:
    name = base_name(src, VIDEO | AUDIO, lambda _p: ".mp4" if burned else ".srt")
    return (out_dir or src.parent) / (f"{name}-subtitled.mp4" if burned else f"{name}.srt")


def subtitle(src: Path, burned: bool, language: str | None, names: list[str], out_dir: Path | None) -> Path:
    if burned and src.suffix.lower() not in VIDEO:
        raise ToolError("only a video can have subtitles burned in; without --burn you get an .srt")

    def make(partial: Path) -> None:
        heard = listen_by_word(src, language, names)
        if not heard.segments:
            raise ToolError("no speech found")
        if burned:
            style = style_for(*frame_size(src))
            burn(src, cues(heard.segments, style.line), style, partial)
        else:
            partial.write_text(as_srt(cues(heard.segments, LINE)), encoding="utf-8")

    return produce(target_for(src, burned, out_dir), make)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="videos (or sound) and/or folders")
    parser.add_argument("--burn", action="store_true", help="draw the captions into the picture (a new video)")
    parser.add_argument("-l", "--language", help="the language spoken, e.g. en, de, es (found by itself otherwise)")
    parser.add_argument("-w", "--words", metavar="WORDS",
                        help='names and terms to spell right, e.g. "Fabrica, Real-ESRGAN", or a file of them')
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    names = words_from(args.words)
    accepts = VIDEO if args.burn else VIDEO | AUDIO

    def done_before(path: Path) -> bool:  # earlier results ("-subtitled", "-subtitled (2)") and videos done already
        return bool(re.search(r"-subtitled( \(\d+\))?$", path.stem)) or target_for(path, args.burn, args.out).exists()

    selection = collect(args.paths, accepts, skip=done_before)
    return batch(selection, lambda src: subtitle(src, args.burn, args.language, names, args.out))


TOOL = Tool(
    name="subtitles",
    summary="Add captions to a video, timed to the words",
    example="fabrica subtitles talk.mp4 --burn",
    usage="""examples:
  fabrica subtitles talk.mp4             talk.srt, for YouTube, a video editor or any player
  fabrica subtitles reel.mov --burn      reel-subtitled.mp4: the captions drawn into the picture, for Reels and
                                         Shorts (sized for vertical video too)
  fabrica subtitles talk.mp4 -l de       the language, when Whisper shouldn't guess it
  fabrica subtitles demo.mp4 -w "Fabrica"   names spelled right

Captions break at sentences and pauses, two lines at most. The speech model (1.6 GB) downloads the first time.""",
    engines=("ffmpeg", "speech"),
    models=("speech", "speech-vad") if MAC else (),
    arguments=arguments,
    run=main,
)
