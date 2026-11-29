"""voice: clean up speech in a recording: background noise and hum removed, the volume made even."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from fabrica.core import ToolError, base_name, batch, collect, produce, run
from fabrica.engines import need
from fabrica.models import MODELS, ensure
from fabrica.tool import Tool

AUDIO = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus", ".aif", ".aiff"})
VIDEO = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm"})
TAG = "-clear"
# Noise is lowered by up to 35 dB, not erased: a little room tone left keeps a voice sounding like a person.
NOISE_LIMIT_DB = "35"
# A low cut for rumble and handling noise, then speech loudness as podcasts and video platforms expect it.
FINISH = "highpass=f=70,loudnorm=I=-16:TP=-1.5:LRA=11"
KEEP_AS_IS = {".mp3": ["-c:a", "libmp3lame", "-q:a", "2"], ".wav": ["-c:a", "pcm_s16le"], ".flac": ["-c:a", "flac"],
              ".m4a": ["-c:a", "aac", "-b:a", "192k"]}
MEDIA_TIMEOUT_S = 3 * 3600


def result_suffix(src: Path) -> str:
    """Video keeps its container; sound keeps a common format, anything else becomes .m4a."""
    suffix = src.suffix.lower()
    return suffix if suffix in VIDEO or suffix in KEEP_AS_IS else ".m4a"


def target_for(src: Path, out_dir: Path | None) -> Path:
    return (out_dir or src.parent) / f"{base_name(src, AUDIO | VIDEO, result_suffix)}{TAG}{result_suffix(src)}"


def clear(src: Path, out: Path) -> None:
    ffmpeg = need("ffmpeg")
    cleaner = ensure(MODELS["voice"])
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        raw = work / "voice.wav"
        # DeepFilterNet works on 48 kHz sound; one channel is what a voice recording is.
        run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-ac", "1",
             "-ar", "48000", "-c:a", "pcm_s16le", str(raw)], "ffmpeg", MEDIA_TIMEOUT_S)
        run([str(cleaner), "--compensate-delay", "--atten-lim-db", NOISE_LIMIT_DB, "--output-dir", str(work / "out"),
             str(raw)], "the voice cleaner", MEDIA_TIMEOUT_S)
        cleaned = work / "out" / raw.name
        if not cleaned.exists():
            raise ToolError("the voice cleaner wrote nothing")
        if src.suffix.lower() in VIDEO:  # the picture copied untouched, the new sound beside it
            sound = ["-c:a", "libopus", "-b:a", "160k"] if out.suffix == ".webm" else ["-c:a", "aac", "-b:a", "192k"]
            run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-i", str(cleaned),
                 "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", FINISH, *sound,
                 "-ar", "48000", "-shortest", str(out)], "ffmpeg", MEDIA_TIMEOUT_S)
        else:
            codec = KEEP_AS_IS.get(out.suffix, KEEP_AS_IS[".m4a"])
            run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(cleaned), "-af", FINISH,
                 *codec, "-ar", "48000", str(out)], "ffmpeg", MEDIA_TIMEOUT_S)


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE", help="recordings (sound or video), folders")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    def done_before(path: Path) -> bool:
        return path.stem.endswith(TAG) or TAG + " (" in path.stem or target_for(path, args.out).exists()

    selection = collect(args.paths, AUDIO | VIDEO, skip=done_before)
    return batch(selection, lambda src: produce(target_for(src, args.out), lambda partial: clear(src, partial)))


TOOL = Tool(
    name="voice",
    summary="Clean up speech: less noise, even volume",
    example="fabrica voice interview.m4a",
    usage="""examples:
  fabrica voice interview.m4a            interview-clear.m4a: fan, traffic and hum removed, the volume even
  fabrica voice talk.mov                 talk-clear.mov: the same picture, with the cleaned sound
  fabrica voice ~/Recordings             every recording in the folder

Noise is lowered a lot but not to silence, so the voice still sounds natural; the loudness is set the way podcasts
and video sites expect it (-16 LUFS). The voice cleaner (DeepFilterNet, 30 MB) downloads the first time.""",
    engines=("ffmpeg",),
    models=("voice",),
    arguments=arguments,
    run=main,
)
