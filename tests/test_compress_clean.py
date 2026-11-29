import io
import subprocess
import zipfile
from pathlib import Path

import pikepdf
import pytest
from PIL import Image

from fabrica.cli import main
from fabrica.core import ToolError
from fabrica.tools.clean import clean_jpeg, clean_png, clean_webp, kinds_in
from fabrica.tools.compress import label, parse_size, video_plan
from tests.helpers import clip, needs

# ---------- compress ----------


def test_sizes_read_the_way_people_write_them() -> None:
    assert parse_size("25MB") == 25_000_000 and parse_size("500 kb") == 500_000 and parse_size("1,5GB") == 1_500_000_000
    assert parse_size("8") == 8_000_000  # a bare number means MB
    assert label(25_000_000) == "25MB" and label(1_500_000) == "1.5MB" and label(300_000) == "300KB"
    with pytest.raises(ToolError, match="not a size"):
        parse_size("big")


def test_a_video_plan_keeps_the_picture_sharp_and_the_sound_clear() -> None:
    video, audio, height = video_plan(25_000_000, 60, 1920, 1080, 30, True)  # a minute into an email
    assert audio == 128 and 3000 < video < 3200 and height == 1080
    video, audio, height = video_plan(8_000_000, 240, 1920, 1080, 30, True)  # four minutes into 8 MB
    assert audio == 64 and height < 720
    assert video_plan(25_000_000, 60, 1920, 1080, 30, False)[1] == 0  # no sound, no sound track
    with pytest.raises(ToolError, match="choose a bigger size"):
        video_plan(1_000_000, 3600, 1920, 1080, 30, True)


@needs("ffmpeg", "ffprobe")
def test_a_video_lands_under_the_size(tmp_path: Path) -> None:
    source = tmp_path / "clip.mov"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-f",
                    "lavfi", "-i", "sine", "-t", "6", "-c:v", "libx264", "-crf", "10", "-c:a", "aac", str(source)],
                   check=True)
    assert source.stat().st_size > 1_500_000
    assert main(["compress", str(source), "600KB"]) == 0
    result = tmp_path / "clip-600KB.mp4"
    assert 300_000 < result.stat().st_size <= 600_000


@needs("vips", "vipsheader")
def test_an_image_lands_under_the_size_and_small_files_are_left_alone(tmp_path: Path,
                                                                     capsys: pytest.CaptureFixture[str]) -> None:
    Image.effect_noise((1600, 1200), 60).convert("RGB").save(tmp_path / "noise.png")  # hard to compress
    assert main(["compress", str(tmp_path / "noise.png"), "200KB"]) == 0
    made = tmp_path / "noise-200KB.jpg"
    assert made.stat().st_size <= 200_000
    Image.new("RGB", (10, 10)).save(tmp_path / "tiny.jpg")
    assert main(["compress", str(tmp_path / "tiny.jpg"), "1MB"]) == 0
    assert "tiny.jpg is already under 1MB" in capsys.readouterr().out
    assert not (tmp_path / "tiny-1MB.jpg").exists()


def test_a_pdfs_pictures_get_smaller(tmp_path: Path) -> None:
    picture = Image.effect_noise((2400, 1800), 40).convert("RGB")
    picture.save(tmp_path / "scan.pdf", save_all=True, append_images=[picture.rotate(90, expand=True)], quality=95)
    assert (tmp_path / "scan.pdf").stat().st_size > 1_000_000
    assert main(["compress", str(tmp_path / "scan.pdf"), "1MB"]) == 0
    result = tmp_path / "scan-1MB.pdf"
    assert result.stat().st_size <= 1_000_000
    with pikepdf.open(result) as pdf:
        assert len(pdf.pages) == 2


# ---------- clean ----------


def phone_photo(path: Path) -> Path:
    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0112] = "PhoneMaker", "Phone 15", 6
    exif[0x8825] = {1: "N", 2: (47.0, 29.0, 52.0), 3: "E", 4: (19.0, 2.0, 25.0)}
    Image.effect_noise((64, 48), 50).convert("RGB").save(path, exif=exif, quality=90)
    return path


def test_a_photo_loses_its_location_and_camera_but_not_a_pixel_or_its_rotation(tmp_path: Path) -> None:
    data, found = clean_jpeg(phone_photo(tmp_path / "phone.jpg").read_bytes())
    (tmp_path / "clean.jpg").write_bytes(data)
    with Image.open(tmp_path / "phone.jpg") as before, Image.open(tmp_path / "clean.jpg") as after:
        assert before.tobytes() == after.tobytes()
        exif = after.getexif()
        assert dict(exif) == {0x0112: 6} and not exif.get_ifd(0x8825)
    assert kinds_in(found) == ["GPS location", "camera or phone"]


def test_png_and_webp_lose_their_text_and_exif(tmp_path: Path) -> None:
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "Ada")
    Image.new("RGB", (8, 8), "red").save(tmp_path / "a.png", pnginfo=info)
    data, found = clean_png((tmp_path / "a.png").read_bytes())
    assert b"Ada" not in data and kinds_in(found) == ["author"]
    (tmp_path / "clean.png").write_bytes(data)
    assert Image.open(tmp_path / "clean.png").getpixel((1, 1)) == (255, 0, 0)
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    Image.new("RGB", (8, 8), "blue").save(tmp_path / "b.webp", exif=exif)
    data, found = clean_webp((tmp_path / "b.webp").read_bytes())
    assert b"PhoneMaker" not in data and found
    (tmp_path / "clean.webp").write_bytes(data)
    assert Image.open(tmp_path / "clean.webp").size == (8, 8)


@needs("ffmpeg", "ffprobe")
def test_a_video_keeps_every_frame_but_not_where_it_was_filmed(tmp_path: Path,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    clip(tmp_path / "plain.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(tmp_path / "plain.mp4"), "-c", "copy", "-metadata",
                    "location=+47.4979+019.0402/", "-metadata", "com.apple.quicktime.make=PhoneMaker",
                    "-movflags", "use_metadata_tags", str(tmp_path / "trip.mp4")], check=True)
    assert main(["clean", str(tmp_path / "trip.mp4")]) == 0
    tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json",
                           str(tmp_path / "trip-clean.mp4")], capture_output=True, text=True, check=True).stdout
    assert "47.4979" not in tags and "PhoneMaker" not in tags
    assert "trip.mp4: removed GPS location, camera or phone" in capsys.readouterr().out
    assert main(["clean", str(tmp_path / "plain.mp4")]) == 0  # an ordinary video: nothing claimed
    assert "plain.mp4: removed nothing that identifies anyone" in capsys.readouterr().out


def test_documents_lose_their_author(tmp_path: Path) -> None:
    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.docinfo["/Author"] = "Ada Lovelace"
    pdf.save(tmp_path / "doc.pdf")
    with zipfile.ZipFile(tmp_path / "notes.docx", "w") as docx:
        docx.writestr("docProps/core.xml", '<cp:coreProperties><dc:creator>Ada Lovelace</dc:creator>'
                                           '<dcterms:created xsi:type="x">2026-01-01</dcterms:created>'
                                           '</cp:coreProperties>')
        docx.writestr("word/document.xml", "<w:document>Hello</w:document>")
    assert main(["clean", str(tmp_path / "doc.pdf"), str(tmp_path / "notes.docx")]) == 0
    assert b"Ada" not in (tmp_path / "doc-clean.pdf").read_bytes()
    with pikepdf.open(tmp_path / "doc-clean.pdf") as cleaned:
        assert len(cleaned.pages) == 1
    with zipfile.ZipFile(tmp_path / "notes-clean.docx") as docx:
        assert b"Ada" not in docx.read("docProps/core.xml")
        assert docx.read("word/document.xml") == b"<w:document>Hello</w:document>"


def test_harmless_metadata_isnt_reported_as_personal(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112], exif[0x011A] = 1, 72.0  # orientation and resolution: what every editor writes
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "PNG", exif=exif)
    cleaned, found = clean_png(buffer.getvalue())
    assert kinds_in(found) == [] and b"eXIf" not in cleaned
    phone = Image.Exif()
    phone[0x010F], phone[0x8825] = "PhoneMaker", {1: "N", 2: (47.0, 29.0, 52.0)}
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "WEBP", exif=phone)
    cleaned, found = clean_webp(buffer.getvalue())
    assert kinds_in(found) == ["GPS location", "camera or phone"] and b"PhoneMaker" not in cleaned
    flags = cleaned[cleaned.find(b"VP8X") + 8] if b"VP8X" in cleaned else 0
    assert not flags & 0x0C  # the header no longer claims EXIF or XMP inside
