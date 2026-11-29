import platform
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from fabrica import speech
from fabrica.cli import main
from fabrica.models import MODELS, ready
from fabrica.speech import Heard, Segment, collapse_repeats, segments_from, without_runs
from fabrica.tools import transcribe
from fabrica.tools.transcribe import as_markdown, as_text, clock, paragraphs, words_from

# Real speech needs macOS's `say` to make it and the speech model already downloaded (1.6 GB; never on CI).
can_listen = pytest.mark.skipif(
    platform.system() != "Darwin" or shutil.which("whisper-cli") is None or not ready(MODELS["speech"]),
    reason="needs macOS, whisper.cpp and the speech model")


def test_whispers_json_becomes_clean_timed_segments() -> None:
    raw = {"transcription": [{"offsets": {"from": 0, "to": 2000}, "text": " Hello there."},
                             {"offsets": {"from": 2000, "to": 3000}, "text": " [BLANK_AUDIO]"},
                             {"offsets": {"from": 3000, "to": 5000}, "text": " See you soon."}]}
    assert segments_from(raw) == [Segment(0, 2000, "Hello there."), Segment(3000, 5000, "See you soon.")]
    assert segments_from({"transcription": "nonsense"}) == []


def test_loops_on_silence_are_said_once_but_real_repeats_stay() -> None:
    assert collapse_repeats("the end of the show " * 5).strip() == "the end of the show"
    assert collapse_repeats("Go. Go. Go. Go.") == "Go. Go. Go. Go."
    same = [Segment(i, i + 1, "Thanks for watching.") for i in range(5)]
    assert without_runs(same) == same[:1] and without_runs(same[:3]) == same[:3]


def test_paragraphs_break_about_once_a_minute_at_a_sentence() -> None:
    segs = [Segment(i * 10_000, (i + 1) * 10_000, f"Part {i}" + ("." if i % 4 == 3 else ",")) for i in range(16)]
    paras = paragraphs(segs, 60)
    assert [start for start, _ in paras] == [0, 80_000]
    assert paras[0][1].startswith("Part 0, Part 1,") and paras[0][1].endswith("Part 7.")
    no_stops = [Segment(i * 10_000, (i + 1) * 10_000, f"word {i}") for i in range(40)]
    assert [start for start, _ in paragraphs(no_stops, 60)] == [0, 180_000, 360_000]


def test_the_transcript_says_what_it_is() -> None:
    heard = Heard([Segment(0, 90_000, "Welcome to the show.")], "en")
    text = as_markdown("Episode 1", heard, date(2026, 11, 29))
    assert text.startswith("# Episode 1\n") and "1:30" in text and "language: en" in text
    assert "**[00:00]** Welcome to the show." in text and "Whisper large-v3-turbo" in text
    assert as_text(heard) == "Welcome to the show.\n"
    assert "(no speech found)" in as_markdown("Quiet", Heard([], ""), date(2026, 11, 29))
    assert clock(65_000) == "01:05" and clock(3_725_000) == "1:02:05"


def test_words_come_as_a_list_or_a_file(tmp_path: Path) -> None:
    assert words_from("Fabrica, Real-ESRGAN ,") == ["Fabrica", "Real-ESRGAN"]
    (tmp_path / "names.txt").write_text("Ada Lovelace\nCharles Babbage, Analytical Engine\n")
    assert words_from(str(tmp_path / "names.txt")) == ["Ada Lovelace", "Charles Babbage", "Analytical Engine"]
    assert words_from(None) == []


def test_recordings_sharing_a_name_get_their_own_transcripts(tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "talk.mp4").write_bytes(b"v")
    (tmp_path / "talk.m4a").write_bytes(b"a")
    (tmp_path / "talk-mp4.transcript.md").write_text("done earlier")
    heard: list[str] = []

    def fake(media: Path, language: str | None, names: list[str]) -> Heard:
        heard.append(media.name)
        return Heard([Segment(0, 1000, "Hi.")], "en")

    monkeypatch.setattr(transcribe, "listen", fake)
    assert main(["transcribe", str(tmp_path)]) == 0
    assert heard == ["talk.m4a"]  # the .mp4 was done; the .m4a wasn't skipped by mistake
    assert (tmp_path / "talk-m4a.transcript.md").read_text().startswith("# talk\n")


def test_the_spoken_words_reach_the_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[list[str]] = []

    def fake_whisper(wav: Path, out: Path, language: str | None, prompt: str | None, by_word: bool) -> Heard:
        sent.append([language or "", prompt or ""])
        return Heard([], language or "")

    monkeypatch.setattr(speech, "to_wav", lambda media, wav: wav.write_bytes(b""))
    monkeypatch.setattr("fabrica.speech.shutil.which", lambda _program: "/bin/whisper-cli")
    monkeypatch.setattr(speech, "with_whisper_cpp", fake_whisper)
    speech.listen(tmp_path / "a.m4a", "de", ["Fabrica"])
    assert sent == [["de", "Names and terms: Fabrica."]]


@can_listen
def test_real_speech_with_names_spelled_right(tmp_path: Path) -> None:
    voice = tmp_path / "pitch.aiff"
    subprocess.run(["say", "-o", str(voice), "Fabrica converts, compresses and upscales files on your computer."],
                   check=True)
    assert main(["transcribe", str(voice), "-w", "Fabrica"]) == 0
    text = (tmp_path / "pitch.transcript.md").read_text()
    assert "Fabrica" in text and "upscales" in text and "**[00:00]**" in text and "language: en" in text
