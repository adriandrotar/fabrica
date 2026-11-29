import os
import platform
from pathlib import Path

import pytest

from fabrica.cli import main
from fabrica.core import ToolError
from fabrica.engines import find
from fabrica.tools import upscale
from fabrica.tools.cutout import target_for as cutout_target
from fabrica.tools.upscale import EARLIER_RESULT, result_format, target_for
from tests.helpers import image, needs, phone_jpeg, size

FLOWER = Path("/Library/User Pictures/Flowers/Yellow Daisy.heic")  # ships with macOS
# The upscaler needs a GPU; CI machines have none it can use, so there it's checked on a real computer only.
with_a_gpu = pytest.mark.skipif(bool(os.environ.get("CI")), reason="needs a GPU (not on CI machines)")


def test_upscale_keeps_common_formats_and_names_results_by_scale() -> None:
    assert result_format(Path("a.JPEG"), None) == "jpg" and result_format(Path("a.heic"), None) == "png"
    assert result_format(Path("a.png"), "webp") == "webp"
    assert target_for(Path("/x/cat.jpg"), 2, None, None) == Path("/x/cat@2x.jpg")
    assert target_for(Path("/x/cat.heic"), 4, None, Path("/out")) == Path("/out/cat@4x.png")
    assert target_for(Path("/x/cat.jpg"), 4, "webp", None) == Path("/x/cat@4x.webp")
    assert EARLIER_RESULT.search("cat@4x") and EARLIER_RESULT.search("cat@2x (2)") and not EARLIER_RESULT.search("x4")


@with_a_gpu
@needs("vips", "vipsheader")
def test_upscale_makes_a_phone_photo_bigger_and_upright(tmp_path: Path) -> None:
    phone_jpeg(tmp_path / "phone.jpg", 30, 20, orientation=6)  # stored sideways, shown upright
    (tmp_path / "plain-for-phone.png").unlink()  # the helper's own leftover
    assert main(["upscale", str(tmp_path / "phone.jpg"), "-s", "2"]) == 0
    assert size(tmp_path / "phone@2x.jpg") == (40, 60)  # ×2 of the upright 20×30, whole (not ×4 cropped)
    assert main(["upscale", str(tmp_path)]) == 0  # the folder: only phone.jpg at ×4, not its @2x result
    assert sorted(p.name for p in tmp_path.iterdir()) == ["phone.jpg", "phone@2x.jpg", "phone@4x.jpg"]


@needs("vips", "vipsheader")
def test_upscale_says_when_there_is_no_gpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    image(tmp_path / "a.png", 4, 4)

    def no_vulkan(command: list[str], what: str, timeout_s: float) -> None:
        raise ToolError("the upscaler failed: vkCreateInstance failed -9")

    monkeypatch.setattr(upscale, "engine", lambda: (Path("/bin/false"), Path("/")))
    monkeypatch.setattr(upscale, "run_showing", lambda command, what, timeout_s, percent: no_vulkan(command, what,
                                                                                                    timeout_s))
    assert main(["upscale", str(tmp_path / "a.png")]) == 1
    assert "needs a GPU it can reach through Vulkan" in capsys.readouterr().err


def test_cutout_results_are_pngs_named_after_the_original() -> None:
    assert cutout_target(Path("/x/cat.heic"), None) == Path("/x/cat-cutout.png")


@pytest.mark.skipif(platform.system() != "Darwin" or not FLOWER.exists(), reason="needs macOS and its sample photos")
@needs("vipsheader")
def test_cutout_lifts_the_subject_and_can_crop_to_it(tmp_path: Path) -> None:
    assert main(["cutout", str(FLOWER), "-o", str(tmp_path)]) == 0
    full = size(tmp_path / "Yellow Daisy-cutout.png")
    assert main(["cutout", str(FLOWER), "--crop", "-o", str(tmp_path)]) == 0
    cropped = size(tmp_path / "Yellow Daisy-cutout (2).png")
    assert cropped[0] < full[0] and cropped[1] < full[1]


@pytest.mark.skipif(find("subject") is None, reason="needs Apple's Vision or rembg")
@needs("vips", "vipsheader")
def test_a_picture_without_a_subject_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    image(tmp_path / "empty.png", 64, 64)
    assert main(["cutout", str(tmp_path / "empty.png")]) == 1
    assert "no clear subject" in capsys.readouterr().err
