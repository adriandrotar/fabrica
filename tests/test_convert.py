import subprocess
from pathlib import Path

import pytest

from fabrica.cli import main
from fabrica.engines import find
from fabrica.tools.convert import route, split, targets
from tests.helpers import clip, image, needs, phone_jpeg, size


def convert(*args: object) -> int:
    return main(["convert", *(str(a) for a in args)])


def test_each_pair_goes_to_the_right_engine() -> None:
    assert route(".HEIC", "jpeg") == "vips"
    assert route(".mov", "mp3") == "ffmpeg" and route(".gif", "mp4") == "ffmpeg" and route(".gif", "png") == "vips"
    assert route(".docx", "pdf") == "office" and route(".xlsx", "pdf") == "office" and route(".doc", "docx") == "office"
    assert route(".md", "pdf") == "pandoc+office" and route(".docx", "md") == "pandoc"
    assert route(".mov", "docx") is None and route(".jpg", "jpeg") is None and route(".mp3", "mp4") is None


def test_it_can_say_what_a_file_can_become(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert targets(".docx") == ["md", "html", "odt", "rtf", "epub", "txt", "pdf"]
    assert "mp3" in targets(".mov") and "docx" not in targets(".mov")
    (tmp_path / "clip.mov").write_text("x")
    assert convert(tmp_path / "clip.mov") == 0
    assert "clip.mov can become: mp4" in capsys.readouterr().out


def test_the_last_word_is_the_format_unless_it_is_a_file(tmp_path: Path) -> None:
    assert split(["a.heic", "b.heic", "JPEG"], None) == ([Path("a.heic"), Path("b.heic")], "jpg")
    (tmp_path / "png").write_text("a file that happens to be called png")
    named = str(tmp_path / "png")
    assert split(["a.heic", named], None) == ([Path("a.heic"), Path(named)], None)
    assert split(["a.heic"], "png") == ([Path("a.heic")], "png")


def test_a_wrong_target_explains_the_options(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "clip.mov").write_text("x")
    assert convert(tmp_path / "clip.mov", "docx") == 2
    assert "can't become .docx; .mov files can become: mp4" in capsys.readouterr().err


@needs("vips", "vipsheader")
def test_images_convert_and_transparency_becomes_white(tmp_path: Path) -> None:
    image(tmp_path / "clear.png", 8, 6, bands=4)
    assert convert(tmp_path / "clear.png", "jpg") == 0
    pixel = subprocess.run(["vips", "getpoint", str(tmp_path / "clear.jpg"), "1", "1"], capture_output=True,
                           text=True, check=True).stdout.split()
    assert pixel == ["255", "255", "255"]


@needs("vips", "vipsheader")
def test_a_phone_photo_comes_out_upright(tmp_path: Path) -> None:
    phone_jpeg(tmp_path / "phone.jpg", 30, 50, orientation=6)
    assert convert(tmp_path / "phone.jpg", "png") == 0
    assert size(tmp_path / "phone.png") == (50, 30)


@needs("vips", "vipsheader")
def test_many_files_and_folders_at_once(tmp_path: Path) -> None:
    image(tmp_path / "a.png", 4, 4)
    image(tmp_path / "b.webp", 4, 4)
    (tmp_path / "readme.txt").write_text("not an image")
    assert convert(tmp_path, "jpg", "-o", tmp_path / "out") == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["a.jpg", "b.jpg"]
    assert convert(tmp_path / "a.png", tmp_path / "b.webp", "--to", "webp") == 0  # b.webp: already webp, no error
    assert (tmp_path / "a.webp").exists() and not (tmp_path / "b (2).webp").exists()


@needs("ffmpeg", "vips", "vipsheader")
def test_video_becomes_mp4_gif_and_sound(tmp_path: Path) -> None:
    clip(tmp_path / "clip.mov")
    for fmt in ("mp4", "gif", "mp3"):
        assert convert(tmp_path / "clip.mov", fmt) == 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width", "-of", "csv=p=0",
                            str(tmp_path / "clip.mp4")], capture_output=True, text=True, check=True).stdout
    assert "h264,160" in probe and "aac" in probe  # even width for H.264
    assert size(tmp_path / "clip.gif")[0] == 161
    assert (tmp_path / "clip.mp3").stat().st_size > 0


@needs("pandoc")
def test_documents_round_trip(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("# Plan\n\nSome **bold** words.\n")
    assert convert(tmp_path / "notes.md", "docx") == 0
    assert convert(tmp_path / "notes.docx", "md", "-o", tmp_path / "back") == 0
    assert "**bold**" in (tmp_path / "back" / "notes.md").read_text()


@needs("pandoc")
def test_txt_means_plain_text_not_markdown(tmp_path: Path) -> None:
    (tmp_path / "letter.md").write_text("# Letter\n\nSome **bold** words.\n")
    assert convert(tmp_path / "letter.md", "txt") == 0
    text = (tmp_path / "letter.txt").read_text()
    assert "bold" in text and "**" not in text and "#" not in text


@needs("vips", "vipsheader")
def test_running_a_folder_again_only_converts_new_files(tmp_path: Path) -> None:
    image(tmp_path / "a.png", 4, 4)
    assert convert(tmp_path, "jpg") == 0
    image(tmp_path / "b.png", 4, 4)
    assert convert(tmp_path, "jpg") == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg", "a.png", "b.jpg", "b.png"]


@pytest.mark.skipif(find("office") is None, reason="needs LibreOffice")
@needs("pandoc")
def test_word_becomes_pdf(tmp_path: Path) -> None:
    (tmp_path / "letter.md").write_text("# Letter\n\nHello.\n")
    assert convert(tmp_path / "letter.md", "docx") == 0
    assert convert(tmp_path / "letter.docx", "pdf") == 0
    assert (tmp_path / "letter.pdf").read_bytes()[:5] == b"%PDF-"
