"""transcribe: speech in audio or video to text, with Whisper on this computer."""
from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

from fabrica.core import base_name, batch, collect, produce
from fabrica.engines import MAC
from fabrica.speech import MODEL_NAME, Heard, Segment, listen
from fabrica.tool import Tool

MEDIA = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".oga", ".opus", ".aif", ".aiff", ".mp4",
                   ".mov", ".m4v", ".mkv", ".webm", ".avi"})
SUFFIXES = {"md": ".transcript.md", "txt": ".transcript.txt"}
PARAGRAPH_S = 60  # a new paragraph (and time) about once a minute, at the end of a sentence


def paragraphs(segments: list[Segment], every_s: int) -> list[tuple[int, str]]:
    """Segments joined into paragraphs of about `every_s` seconds, each ending at a sentence. Speech without full stops
    (crosstalk, a game's sound) still breaks at three times that, so every few minutes have a time to jump to."""
    result: list[tuple[int, str]] = []
    start, words = 0, list[str]()
    for segment in segments:
        if not words:
            start = segment.start_ms
        words.append(segment.text)
        span = segment.end_ms - start
        if (span >= every_s * 1000 and re.search(r"[.!?…。]['\"]?$", segment.text)) or span >= 3 * every_s * 1000:
            result.append((start, " ".join(words)))
            words = []
    if words:
        result.append((start, " ".join(words)))
    return result


def clock(ms: int) -> str:
    seconds = ms // 1000
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60:02d}:{rest % 60:02d}"


def as_markdown(title: str, heard: Heard, today: date) -> str:
    length = clock(heard.segments[-1].end_ms) if heard.segments else "00:00"
    language = f" · language: {heard.language}" if heard.language else ""
    head = f"# {title}\n\n_Transcribed on this computer on {today:%Y-%m-%d} with {MODEL_NAME} · {length}{language}_\n"
    body = "\n\n".join(f"**[{clock(start)}]** {text}" for start, text in paragraphs(heard.segments, PARAGRAPH_S))
    return f"{head}\n{body or '_(no speech found)_'}\n"


def as_text(heard: Heard) -> str:
    return "\n\n".join(text for _, text in paragraphs(heard.segments, PARAGRAPH_S)) + "\n"


def words_from(value: str | None) -> list[str]:
    """--words: a list ("Fabrica, Real-ESRGAN") or a file with one per line or comma-separated."""
    if not value:
        return []
    text = Path(value).read_text(encoding="utf-8") if Path(value).is_file() else value
    return [word.strip() for word in re.split(r"[,\n]", text) if word.strip()]


def target_for(media: Path, fmt: str, out_dir: Path | None) -> Path:
    """session.mp4 and session.m4a in one folder get their own transcripts."""
    return (out_dir or media.parent) / f"{base_name(media, MEDIA, lambda _p: SUFFIXES[fmt])}{SUFFIXES[fmt]}"


def transcribe(media: Path, fmt: str, language: str | None, words: list[str], out_dir: Path | None) -> Path:
    def make(partial: Path) -> None:
        heard = listen(media, language, words)
        text = as_markdown(media.stem, heard, date.today()) if fmt == "md" else as_text(heard)
        partial.write_text(text, encoding="utf-8")

    return produce(target_for(media, fmt, out_dir), make)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="audio or video files, and/or folders")
    parser.add_argument("-f", "--format", choices=tuple(SUFFIXES), default="md",
                        help="md: with a time at each paragraph (default); txt: plain text")
    parser.add_argument("-l", "--language", help="the language spoken, e.g. en, de, es (found by itself otherwise)")
    parser.add_argument("-w", "--words", metavar="WORDS",
                        help='names and terms to spell right, e.g. "Fabrica, Real-ESRGAN", or a file of them')
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    words = words_from(args.words)
    selection = collect(args.paths, MEDIA, skip=lambda p: target_for(p, args.format, args.out).exists())
    return batch(selection, lambda media: transcribe(media, args.format, args.language, words, args.out))


TOOL = Tool(
    name="transcribe",
    summary="Turn speech in audio or video into text",
    example="fabrica transcribe interview.m4a",
    usage="""examples:
  fabrica transcribe interview.m4a           interview.transcript.md, with a [mm:ss] time at each paragraph
  fabrica transcribe ~/Recordings            every audio and video file in the folder
  fabrica transcribe talk.mp4 -f txt         plain text, no times
  fabrica transcribe call.mp3 -l de          the language, when Whisper shouldn't guess it
  fabrica transcribe pitch.mov -w "Fabrica, Real-ESRGAN"    names spelled right all the way through

Silence and music are skipped. The speech model (1.6 GB) downloads the first time. In a folder, files that
already have a transcript are skipped.""",
    engines=("ffmpeg", "speech"),
    models=("speech", "speech-vad") if MAC else (),  # faster-whisper on Linux fetches its own copy
    arguments=arguments,
    run=main,
)
