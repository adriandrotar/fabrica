import hashlib
import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from fabrica import engines, models
from fabrica.cli import main
from fabrica.core import ToolError
from fabrica.models import Model, ensure

DATA = bytes(range(256)) * 4096  # 1 MB


class Server(http.server.BaseHTTPRequestHandler):
    """Serves DATA, honours Range, and can be told to break off halfway."""
    cut_after: int | None = None

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        start = int(self.headers["Range"].split("=")[1].rstrip("-")) if self.headers.get("Range") else 0
        body = DATA[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if Server.cut_after is not None:
            self.wfile.write(body[:Server.cut_after])
            self.connection.close()  # gone mid-download
            return
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("FABRICA_CACHE", str(tmp_path / "cache"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    Server.cut_after = None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/model.bin"
    server.shutdown()


def model(url: str, sha: str) -> Model:
    return Model("test", "the test model", url, sha, 1, "model.bin")


def test_a_model_downloads_once_and_is_checked(url: str) -> None:
    good = model(url, hashlib.sha256(DATA).hexdigest())
    path = ensure(good)
    assert path.read_bytes() == DATA and models.ready(good)
    Server.cut_after = 0  # a second download would now fail: it must not happen
    assert ensure(good) == path


def test_a_broken_download_resumes(url: str) -> None:
    good = model(url, hashlib.sha256(DATA).hexdigest())
    Server.cut_after = 300_000
    with pytest.raises(ToolError, match="carry on where it stopped"):
        ensure(good)
    assert models.path_of(good).with_name("model.bin.part").stat().st_size == 300_000
    Server.cut_after = None
    assert ensure(good).read_bytes() == DATA


def test_a_download_that_doesnt_match_is_thrown_away(url: str) -> None:
    bad = model(url, "0" * 64)
    with pytest.raises(ToolError, match="didn't match its known checksum"):
        ensure(bad)
    assert not list(models.cache().iterdir())


def test_the_overview_shows_every_tool(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    shown = capsys.readouterr().out
    assert "Fabrica" in shown and "convert" in shown and "fabrica convert photo.heic jpg" in shown
    assert "fabrica doctor" in shown and "\033[" not in shown  # no colour codes when not on a terminal


def test_doctor_names_whats_missing_and_how_to_install_it(monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("fabrica.engines.shutil.which",
                        lambda program: None if program == "pandoc" else f"/bin/{program}")
    monkeypatch.setattr(engines, "MAC", False)
    assert main(["doctor"]) == 0
    shown = capsys.readouterr().out
    assert "✗ Pandoc" in shown and "✓ FFmpeg" in shown
    assert "works for what's installed; needs Pandoc for the rest" in shown
    assert "sudo apt install pandoc" in shown


def test_the_install_line_groups_a_macs_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engines, "MAC", True)
    assert engines.install_line(["vips", "office", "ffmpeg"]) == \
        "brew install vips ffmpeg && brew install --cask libreoffice"


def test_a_tool_with_no_build_for_this_computer_says_so(monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    from fabrica.tools import upscale

    monkeypatch.setitem(models.NOT_HERE, "upscaler", "Real-ESRGAN has no build for Linux on ARM")
    monkeypatch.setattr("fabrica.cli.NOT_HERE", models.NOT_HERE)
    monkeypatch.setattr(upscale, "NOT_HERE", models.NOT_HERE)
    assert main(["doctor"]) == 0
    assert "✗ upscale      not available on this computer: Real-ESRGAN has no build" in capsys.readouterr().out
    with pytest.raises(ToolError, match="isn't available on this computer"):
        upscale.engine()
