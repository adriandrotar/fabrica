"""The awkward files real people have: damaged ones, odd sizes, phone portrait video, print-ready CMYK, motion photos,
documents with photos pasted in. Each was a bug once."""
import errno
import io
import os
import subprocess
import zipfile
from pathlib import Path

import pikepdf
import pytest
from PIL import Image

from fabrica import finder
from fabrica.cli import main
from fabrica.models import MODELS, ready
from fabrica.tools.clean import clean_jpeg
from fabrica.tools.compress import has_alpha, probe
from fabrica.tools.ocr import has_text
from fabrica.tools.subtitles import Cue, burn, style_for
from tests.helpers import needs


def gps_photo() -> bytes:
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    exif[0x8825] = {1: "N", 2: (47.0, 29.0, 52.0), 3: "E", 4: (19.0, 2.0, 25.0)}
    buffer = io.BytesIO()
    Image.effect_noise((32, 24), 50).convert("RGB").save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


def test_a_damaged_file_doesnt_stop_the_rest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a-locked.docx").write_bytes(b"\xd0\xcf\x11\xe0 an old or password-protected Office file")
    (tmp_path / "b-photo.jpg").write_bytes(gps_photo())
    assert main(["clean", str(tmp_path)]) == 1
    out = capsys.readouterr()
    assert "✗ a-locked.docx: couldn't be read" in out.err and "✓ b-photo.jpg → b-photo-clean.jpg" in out.out


def test_a_motion_photos_attached_video_goes_too() -> None:
    attached = b"\x00\x00\x00\x18ftypmp42" + b"location +47.4979+019.0402" * 4
    cleaned, found = clean_jpeg(gps_photo() + attached)
    assert cleaned.endswith(b"\xff\xd9") and b"location" not in cleaned
    assert "trailer: attached video or second image" in found


def test_photos_inside_documents_lose_their_location_and_comments_their_author(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "report.docx", "w") as docx:
        docx.writestr("word/document.xml", '<w:document><w:ins w:author="Ada" w:date="2026"/>'
                                           '<w:bookmarkStart w:name="intro"/></w:document>')
        docx.writestr("word/media/image1.jpeg", gps_photo())
        docx.writestr("docProps/custom.xml", "<Properties><property name='Client'><vt:lpwstr>Acme Ltd</vt:lpwstr>"
                                             "</property></Properties>")
    pdf = pikepdf.new()
    pdf.add_blank_page()
    photo = pikepdf.Stream(pdf, gps_photo())
    photo.Type, photo.Subtype, photo.Width, photo.Height = pikepdf.Name.XObject, pikepdf.Name.Image, 32, 24
    photo.ColorSpace, photo.BitsPerComponent, photo.Filter = pikepdf.Name.DeviceRGB, 8, pikepdf.Name.DCTDecode
    pdf.pages[0].Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=photo))
    pdf.save(tmp_path / "scan.pdf")
    assert main(["clean", str(tmp_path / "report.docx"), str(tmp_path / "scan.pdf")]) == 0
    with zipfile.ZipFile(tmp_path / "report-clean.docx") as docx:
        document = docx.read("word/document.xml")
        assert b'w:author=""' in document and b'w:name="intro"' in document  # bookmarks untouched
        assert b"PhoneMaker" not in docx.read("word/media/image1.jpeg")
        assert b"Acme" not in docx.read("docProps/custom.xml")
    assert b"PhoneMaker" not in (tmp_path / "scan-clean.pdf").read_bytes()


@needs("vips", "vipsheader")
def test_a_print_ready_cmyk_photo_isnt_taken_for_transparent(tmp_path: Path) -> None:
    Image.new("CMYK", (8, 8), (0, 80, 160, 0)).save(tmp_path / "print.jpg")
    Image.new("RGBA", (8, 8), (0, 0, 0, 0)).save(tmp_path / "logo.png")
    assert not has_alpha(tmp_path / "print.jpg") and has_alpha(tmp_path / "logo.png")


@needs("ffmpeg", "ffprobe")
def test_a_phones_portrait_video_is_planned_upright(tmp_path: Path) -> None:
    stored = tmp_path / "stored.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10", "-t", "1",
                    "-c:v", "libx264", str(stored)], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-display_rotation", "90", "-i", str(stored), "-c", "copy",
                    str(tmp_path / "portrait.mp4")], check=True)
    _, width, height, _, _ = probe(tmp_path / "portrait.mp4")
    assert (width, height) == (180, 320)


@needs("ffmpeg", "ffprobe")
def test_burning_works_on_odd_sizes_and_sound_mp4_cant_hold(tmp_path: Path) -> None:
    camera = tmp_path / "camera.avi"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=321x241:rate=10", "-f",
                    "lavfi", "-i", "sine", "-t", "2", "-c:v", "mjpeg", "-c:a", "adpcm_ima_wav", str(camera)],
                   check=True)
    burn(camera, [Cue(200, 1500, ("Hello",))], style_for(321, 241), tmp_path / "out.mp4")
    probe_out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width", "-of",
                                "csv=p=0", str(tmp_path / "out.mp4")], capture_output=True, text=True).stdout
    assert "h264,320" in probe_out and "aac" in probe_out


def test_a_pdfs_text_is_found_where_pages_inherit_it_or_draw_it_in_a_form(tmp_path: Path) -> None:
    def font() -> pikepdf.Dictionary:
        return pikepdf.Dictionary(F1=pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                        BaseFont=pikepdf.Name.Helvetica))

    inherited = pikepdf.new()
    inherited.add_blank_page()
    inherited.Root.Pages.Resources = pikepdf.Dictionary(Font=font())
    if "/Resources" in inherited.pages[0].obj:
        del inherited.pages[0].obj.Resources
    inherited.save(tmp_path / "inherited.pdf")
    stamped = pikepdf.new()
    stamped.add_blank_page()
    form = pikepdf.Stream(stamped, b"BT /F1 12 Tf (Hi) Tj ET")
    form.Type, form.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
    form.BBox, form.Resources = [0, 0, 100, 100], pikepdf.Dictionary(Font=font())
    stamped.pages[0].Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Fm0=form))
    stamped.save(tmp_path / "stamped.pdf")
    blank = pikepdf.new()
    blank.add_blank_page()
    blank.save(tmp_path / "blank.pdf")
    assert has_text(tmp_path / "inherited.pdf") and has_text(tmp_path / "stamped.pdf")
    assert not has_text(tmp_path / "blank.pdf")
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    assert not has_text(tmp_path / "broken.pdf")  # unreadable: left to OCR, which says what's wrong


@needs("tesseract", "vips", "vipsheader")
def test_ocr_results_reach_another_drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import ImageDraw, ImageFont

    page = Image.new("RGB", (1200, 400), "white")
    ImageDraw.Draw(page).text((80, 150), "Another drive", font=ImageFont.load_default(60), fill="black")
    page.save(tmp_path / "page.png")
    real_rename = os.rename

    def across_drives(src: str, dst: str) -> None:  # what moving between volumes looks like to Python
        if "/page" in str(dst) or "partial" in str(dst):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", across_drives)
    assert main(["ocr", str(tmp_path / "page.png"), "--text"]) == 0
    assert "Another" in (tmp_path / "page.txt").read_text()


@pytest.mark.skipif(not ready(MODELS["voice"]), reason="needs the voice cleaner downloaded")
@needs("ffmpeg", "ffprobe")
def test_a_webm_keeps_being_a_webm_with_clean_sound(tmp_path: Path) -> None:
    clip = tmp_path / "talk.webm"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-f",
                    "lavfi", "-i", "sine", "-t", "2", "-c:v", "libvpx-vp9", "-c:a", "libopus", str(clip)], check=True)
    assert main(["voice", str(clip)]) == 0
    codecs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                             str(tmp_path / "talk-clear.webm")], capture_output=True, text=True).stdout
    assert "vp9" in codecs and "opus" in codecs


def test_a_finder_result_from_a_selected_folder_can_be_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.jpg").write_text("made")

    class Done:
        returncode, stdout, stderr = 0, "✓ a.heic → a.jpg\n", ""

    monkeypatch.setattr(finder, "LOG", tmp_path / "log")
    monkeypatch.setattr("fabrica.finder.subprocess.run", lambda *_a, **_k: Done())
    assert finder.run_tool("convert", [str(tmp_path), "--to", "jpg"]).made == [tmp_path / "a.jpg"]


def test_a_crash_isnt_reported_as_done(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(finder, "notify", lambda title, message, reveal: said.append(title))
    finder.report("Remove hidden data", finder.Outcome(1, [], [], []))
    assert said == ["Couldn't remove hidden data"]
