"""Speech to timed text, for `transcribe` and `subtitles`, with whichever engine this computer has.

On a Mac, whisper.cpp from Homebrew runs Whisper on the GPU. On Linux, where stable releases don't package it,
faster-whisper (from pip) runs the same model. Both give the same thing back: timed segments of text.
"""
from __future__ import annotations

import itertools
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from fabrica.core import ToolError, run, run_showing
from fabrica.engines import need
from fabrica.models import MODELS, ensure

WHISPER_TIMEOUT_S, AUDIO_TIMEOUT_S = 3 * 3600, 30 * 60  # beyond these, an engine is taken as stuck
MODEL_NAME = "Whisper large-v3-turbo"


@dataclass(frozen=True)
class Segment:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Heard:
    segments: list[Segment]
    language: str  # as Whisper names it: "en", "de", …


def to_wav(media: Path, wav: Path) -> None:
    run([need("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media), "-vn",
         "-ar", "16000", "-ac", "1", str(wav)], "ffmpeg", AUDIO_TIMEOUT_S)


def listen(media: Path, language: str | None, names: list[str]) -> Heard:
    """What's said in an audio or video file, in phrases. `language` None: Whisper works it out. `names`: names
    and terms to expect, so they're spelled right throughout."""
    heard = hear(media, language, names, by_word=False)
    return Heard(without_runs(heard.segments), heard.language)


def listen_by_word(media: Path, language: str | None, names: list[str]) -> Heard:
    """The same, one segment per word with its own timing: what subtitles are cut from."""
    return hear(media, language, names, by_word=True)


def hear(media: Path, language: str | None, names: list[str], by_word: bool) -> Heard:
    prompt = f"Names and terms: {', '.join(names)}." if names else None
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / "audio.wav"
        to_wav(media, wav)
        if shutil.which("whisper-cli"):
            return with_whisper_cpp(wav, Path(folder) / "out", language, prompt, by_word)
        need("speech")
        return with_faster_whisper(wav, language, prompt, by_word)


def with_whisper_cpp(wav: Path, out_base: Path, language: str | None, prompt: str | None, by_word: bool) -> Heard:
    command = [need("speech"), "-m", str(ensure(MODELS["speech"])), "-f", str(wav), "-l", language or "auto",
               "-oj", "-of", str(out_base), "-np", "--vad", "-vm", str(ensure(MODELS["speech-vad"]))]
    if by_word:
        command += ["-ml", "1", "-sow"]  # a segment per word, split at word boundaries
    if prompt:
        command += ["--prompt", prompt, "--carry-initial-prompt"]  # keep the words for the whole recording
    run_showing([*command, "-pp"], "listening", WHISPER_TIMEOUT_S, whisper_percent)
    loaded = json.loads(out_base.with_suffix(".json").read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ToolError("whisper's output wasn't readable")
    result = loaded.get("result")
    found = str(result.get("language") or language or "") if isinstance(result, dict) else language or ""
    return Heard(segments_from(loaded), found)


WHISPER_PROGRESS = re.compile(r"progress\s*=\s*(\d+)%")


def whisper_percent(line: str) -> float | None:
    found = WHISPER_PROGRESS.search(line)
    return float(found.group(1)) if found else None


def segments_from(whisper_json: Mapping[str, object]) -> list[Segment]:
    """whisper.cpp's JSON output → its timed segments, without blank ones or "[BLANK_AUDIO]"-style markers."""
    found: list[Segment] = []
    items = whisper_json.get("transcription")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        offsets = item.get("offsets") or {}
        text = collapse_repeats(re.sub(r"\[[A-Z_ ]+\]", "", str(item.get("text") or "")).strip())
        if text and isinstance(offsets, dict):
            found.append(Segment(int(offsets.get("from", 0)), int(offsets.get("to", 0)), text))
    return found


def with_faster_whisper(wav: Path, language: str | None, prompt: str | None, by_word: bool) -> Heard:
    import ctranslate2
    import numpy as np
    from faster_whisper import WhisperModel

    ctranslate2.set_log_level(logging.ERROR)  # its tips and warnings aren't for the person running Fabrica

    # The samples go in directly: faster-whisper's own file reader depends on PyAV versions that change under it.
    decoded = subprocess.run([need("ffmpeg"), "-nostdin", "-v", "error", "-i", str(wav), "-f", "s16le", "-ac", "1",
                              "-ar", "16000", "-"], capture_output=True, check=False, timeout=AUDIO_TIMEOUT_S)
    if decoded.returncode != 0:
        raise ToolError("ffmpeg couldn't read the sound: " + (decoded.stderr.decode(errors="replace").strip()
                                                              .splitlines() or ["unknown error"])[-1])
    pcm = decoded.stdout
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    model = WhisperModel("large-v3-turbo", device="auto", compute_type="int8")
    pieces, info = model.transcribe(samples, language=language, initial_prompt=prompt, vad_filter=True,
                                    beam_size=5, condition_on_previous_text=False, word_timestamps=by_word)
    show = sys.stderr.isatty() and info.duration > 0
    segments: list[Segment] = []
    for piece in pieces:  # transcribed as it's read: the share of the recording done so far is the progress
        if show:
            print(f"\r  listening: {min(100, int(piece.end * 100 / info.duration))}%", end="", file=sys.stderr,
                  flush=True)
        if by_word:
            segments += [Segment(round(w.start * 1000), round(w.end * 1000), w.word.strip())
                         for w in (piece.words or []) if w.word.strip()]
        elif piece.text.strip():
            segments.append(Segment(round(piece.start * 1000), round(piece.end * 1000),
                                    collapse_repeats(piece.text.strip())))
    if show:
        print("\r" + " " * 20 + "\r", end="", file=sys.stderr, flush=True)
    return Heard(segments, info.language)


def collapse_repeats(text: str) -> str:
    """Whisper's loop on silence or music ("the review of the review of the review…") said once. Only phrases of 4+
    words repeated 4+ times in a row, which is what a loop looks like: "Go. Go. Go." stays exactly as said."""
    def once(match: re.Match[str]) -> str:
        phrase = match.group(1)
        return phrase if len(phrase.split()) >= 4 else match.group(0)

    return re.sub(r"(\b.{12,160}?)(?:\s*\1){3,}", once, text)


def without_runs(segments: list[Segment]) -> list[Segment]:
    """A loop spread over segments, the same line 4+ times in a row, kept once. Up to three in a row are kept as
    they are: that can be real."""
    kept: list[Segment] = []
    for _, group in itertools.groupby(segments, key=lambda s: s.text.strip().lower()):
        same = list(group)
        kept.extend(same if len(same) <= 3 else same[:1])
    return kept
