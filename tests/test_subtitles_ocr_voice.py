import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from fabrica.cli import main
from fabrica.engines import find
from fabrica.models import MODELS, ready
from fabrica.speech import Segment
from fabrica.tools.subtitles import Cue, as_srt, burn, cues, style_for, wrap
from tests.helpers import needs


def words(text: str, every_ms: int = 300, gaps: dict[int, int] | None = None) -> list[Segment]:
    """One timed segment per word, `every_ms` apart; `gaps` adds silence before the word at that index."""
    found, clock = [], 0
    for i, word in enumerate(text.split()):
        clock += (gaps or {}).get(i, 0)
        found.append(Segment(clock, clock + every_ms - 20, word))
        clock += every_ms
    return found


# ---------- subtitles ----------


def test_captions_break_at_sentences_pauses_and_commas() -> None:
    made = cues(words("Hello there. This is the second sentence of the talk."), 42)
    assert [c.lines for c in made] == [("Hello there.",), ("This is the second sentence of the talk.",)]
    paused = cues(words("one two three four", gaps={2: 2000}), 42)
    assert [c.lines for c in paused] == [("one two",), ("three four",)]  # a long pause starts a new caption
    long = cues(words("Larder helps you decide what to eat this week, then plans the days, and writes the "
                      "shopping list for you."), 42)
    assert long[0].lines[-1].endswith("the days,") and long[1].lines == ("and writes the shopping list for you.",)


def test_captions_stay_readable_and_never_overlap() -> None:
    made = cues(words(" ".join(f"word{i}" for i in range(60)), every_ms=250), 42)
    assert all(len(line) <= 42 for c in made for line in c.lines) and all(len(c.lines) <= 2 for c in made)
    assert all(c.end_ms - c.start_ms <= 6400 for c in made)
    assert all(a.end_ms <= b.start_ms for a, b in zip(made, made[1:], strict=False))
    assert wrap("a short one", 42) == ("a short one",)
    assert wrap("these two lines should come out about the same length", 42) == (
        "these two lines should come", "out about the same length")


def test_srt_is_numbered_and_timed_like_every_player_expects() -> None:
    text = as_srt([Cue(2920, 7270, ("Larder helps you", "decide what to eat")), Cue(3_725_000, 3_726_000, ("Hi.",))])
    assert text.startswith("1\n00:00:02,920 --> 00:00:07,270\nLarder helps you\ndecide what to eat\n\n2\n01:02:05,000")


def test_vertical_video_gets_bigger_captions_with_fewer_words_a_line() -> None:
    landscape, vertical = style_for(1920, 1080), style_for(1080, 1920)
    assert landscape.size == 54 and landscape.line == 42
    assert vertical.size > landscape.size and vertical.line < 30
    assert vertical.band[0] + vertical.band[2] < 1920 * 0.9  # above the app's buttons at the bottom


@needs("ffmpeg", "ffprobe")
def test_burned_captions_appear_only_while_they_are_said(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x3060a0:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "3", "-c:v", "libx264", "-c:a", "aac", str(video)],
                   check=True)
    style = style_for(640, 360)
    burn(video, [Cue(1000, 2000, ("Hello there",))], style, tmp_path / "out.mp4")

    def frame_at(seconds: float) -> Image.Image:
        still = tmp_path / f"at{seconds}.png"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", str(seconds), "-i", str(tmp_path / "out.mp4"),
                        "-frames:v", "1", str(still)], check=True)
        return Image.open(still).convert("RGB")

    middle = (320, style.band[0] + style.band[2] - 12)  # inside the caption's box
    assert frame_at(1.5).getpixel(middle) != frame_at(0.5).getpixel(middle)  # shown while said
    assert frame_at(2.5).getpixel(middle) == frame_at(0.5).getpixel(middle)  # gone after
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                            str(tmp_path / "out.mp4")], capture_output=True, text=True, check=True).stdout
    assert "audio" in probe  # the sound is kept


# ---------- ocr ----------


def page_with(text: str, path: Path) -> Path:
    face = ImageFont.load_default(60)
    page = Image.new("RGB", (1700, 600), "white")
    ImageDraw.Draw(page).multiline_text((100, 150), text, font=face, fill="black", spacing=20)
    page.save(path, resolution=300)
    return path


@needs("tesseract", "vips", "vipsheader")
def test_a_scan_becomes_searchable_and_its_text_comes_out(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    page_with("Invoice number 2026\nTotal due today", tmp_path / "scan.pdf")
    assert main(["ocr", str(tmp_path / "scan.pdf"), "--text"]) == 0
    text = (tmp_path / "scan.txt").read_text()
    assert "Invoice" in text and "Total" in text
    assert main(["ocr", str(tmp_path / "scan.pdf")]) == 0
    assert (tmp_path / "scan-searchable.pdf").read_bytes()[:5] == b"%PDF-"
    assert main(["ocr", str(tmp_path / "scan-searchable.pdf")]) == 0  # already has text: left alone
    assert "already has text" in capsys.readouterr().out


@needs("tesseract", "vips", "vipsheader")
def test_a_missing_language_says_how_to_add_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    page_with("Hello", tmp_path / "page.png")
    assert main(["ocr", str(tmp_path / "page.png"), "-l", "xyz"]) == 1
    assert "no 'xyz' language installed" in capsys.readouterr().err


# ---------- voice ----------


@pytest.mark.skipif(shutil.which("say") is None or (bool(os.environ.get("CI")) and not ready(MODELS["voice"])),
                    reason="needs macOS's voice to speak, and the voice cleaner")
@needs("ffmpeg")
def test_noise_goes_and_the_voice_stays(tmp_path: Path) -> None:
    speech = tmp_path / "speech.aiff"
    subprocess.run(["say", "-o", str(speech), "This is a test of the voice cleaner, with a fan in the room."],
                   check=True)
    noisy = tmp_path / "noisy.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(speech), "-f", "lavfi", "-i",
                    "anoisesrc=color=pink:amplitude=0.08:duration=8", "-filter_complex",
                    "[0:a]aresample=48000,apad=pad_dur=3[s];[1:a]aresample=48000[n];"
                    "[s][n]amix=inputs=2:duration=shortest:normalize=0", "-ar", "48000", str(noisy)], check=True)
    assert main(["voice", str(noisy)]) == 0

    def level(path: Path, where: list[str]) -> float:
        report = subprocess.run(["ffmpeg", "-hide_banner", *where, "-i", str(path), "-af", "volumedetect", "-f",
                                 "null", "-"], capture_output=True, text=True).stderr
        return float(report.split("mean_volume:")[1].split("dB")[0])

    def voice_over_noise(path: Path) -> float:  # the speech's level above the noise alone, in the last second
        return level(path, ["-ss", "0.5", "-t", "2"]) - level(path, ["-sseof", "-1"])

    assert voice_over_noise(tmp_path / "noisy-clear.wav") > voice_over_noise(noisy) + 15


def test_the_tools_are_all_there(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    shown = capsys.readouterr().out
    for tool in ("convert", "compress", "clean", "upscale", "cutout", "ocr", "transcribe", "subtitles", "voice"):
        assert f"  {tool}" in shown
    assert find("ffmpeg") is None or "fabrica doctor" in shown
