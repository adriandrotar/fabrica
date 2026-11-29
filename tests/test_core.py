import errno
import os
from pathlib import Path

import pytest

from fabrica.core import Selection, ToolError, base_name, batch, collect, free_name, partial_for, produce

JPG = frozenset({".jpg"})


def test_folders_give_their_supported_files_and_skip_hidden_and_done_ones(tmp_path: Path) -> None:
    for name in ("b.jpg", "a.JPG", ".hidden.jpg", "notes.txt", "a@4x.jpg"):
        (tmp_path / name).write_text("x")
    found = collect([tmp_path], JPG, skip=lambda p: "@4x" in p.stem)
    assert [p.name for p in found.files] == ["a.JPG", "b.jpg"]


def test_a_bad_named_file_is_reported_alone_and_the_rest_still_run(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "ok.jpg").write_text("x")
    picked = collect([tmp_path / "ok.jpg", tmp_path / "notes.txt", tmp_path / "gone.jpg"], JPG, skip=lambda _p: False)
    assert picked.files == [tmp_path / "ok.jpg"]
    assert [(p.name, why.split(" (")[0]) for p, why in picked.rejected] == [
        ("notes.txt", "not a file this tool takes"), ("gone.jpg", "no such file or folder")]
    assert batch(picked, lambda p: p) == 1  # the good one ran, the bad ones count as failures
    (tmp_path / "ok.jpg").unlink()
    with pytest.raises(ToolError, match="nothing to do"):
        collect([tmp_path], JPG, skip=lambda _p: False)


def test_files_sharing_a_stem_get_their_own_result_names(tmp_path: Path) -> None:
    for name in ("a.jpg", "a.png", "b.jpg", "b@4x.png", "c[1].jpg"):
        (tmp_path / name).write_text("x")
    images = frozenset({".jpg", ".png"})

    def png(_path: Path) -> str:  # a tool whose results are all PNG: a.jpg and a.png would clash
        return ".png"

    def own(path: Path) -> str:  # a tool whose results keep the original's extension: they never clash
        return path.suffix

    assert base_name(tmp_path / "a.jpg", images, png) == "a-jpg"
    assert base_name(tmp_path / "a.png", images, png) == "a-png"
    assert base_name(tmp_path / "a.jpg", images, own) == "a"
    assert base_name(tmp_path / "b.jpg", images, png) == "b"  # its own result isn't a twin
    assert base_name(tmp_path / "c[1].jpg", images, png) == "c[1]"  # glob characters in names are taken literally


def test_drives_without_hard_links_still_never_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_links(_src: object, _dst: object) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")  # what exFAT answers

    monkeypatch.setattr(os, "link", no_links)
    (tmp_path / "out.png").write_text("original")

    def make(partial: Path) -> None:
        partial.write_text("new")

    made = produce(tmp_path / "out.png", make)
    assert made.name == "out (2).png" and made.read_text() == "new"
    assert (tmp_path / "out.png").read_text() == "original" and not partial_for(tmp_path / "out.png").exists()

    def move_fails(_src: object, _dst: object) -> None:
        raise OSError(errno.EIO, "Input/output error")  # the drive unplugged mid-move

    monkeypatch.setattr(os, "replace", move_fails)
    with pytest.raises(OSError):
        produce(tmp_path / "out.png", make)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out (2).png", "out.png"]  # no empty placeholder left


def test_nothing_is_ever_overwritten(tmp_path: Path) -> None:
    taken = tmp_path / "photo.jpg"
    taken.write_text("original")
    (tmp_path / "photo (2).jpg").write_text("also taken")
    assert free_name(taken).name == "photo (3).jpg"
    def make(partial: Path) -> None:
        partial.write_text("new")

    made = produce(taken, make)
    assert made.name == "photo (3).jpg" and taken.read_text() == "original"


def test_a_failed_or_empty_result_leaves_nothing_behind(tmp_path: Path) -> None:
    target = tmp_path / "out.png"

    def fails(partial: Path) -> None:
        partial.write_text("half")
        raise ToolError("engine broke")

    with pytest.raises(ToolError, match="engine broke"):
        produce(target, fails)
    def writes_nothing(partial: Path) -> None:
        partial.write_text("")

    with pytest.raises(ToolError, match="wrote nothing"):
        produce(target, writes_nothing)
    assert list(tmp_path.iterdir()) == [] and not partial_for(target).exists()


def test_one_bad_file_doesnt_stop_the_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good, bad = tmp_path / "good.jpg", tmp_path / "bad.jpg"

    def work(path: Path) -> Path:
        if path == bad:
            raise ToolError("damaged")
        return path.with_suffix(".png")

    assert batch(Selection([bad, good]), work) == 1
    out = capsys.readouterr()
    assert "✗ bad.jpg: damaged" in out.err and "✓ good.jpg → good.png" in out.out and "1 done, 1 failed" in out.out


def test_a_long_job_shows_its_progress_and_still_reports_failure(capsys: pytest.CaptureFixture[str],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from fabrica.core import run_showing

    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    script = "for p in 10 50 100; do echo \"progress = $p%\"; done"
    run_showing(["sh", "-c", script], "listening", 30, lambda line: float(line.split("= ")[1].rstrip("%\n"))
                if "progress" in line else None)
    assert "listening: 50%" in capsys.readouterr().err
    with pytest.raises(ToolError, match="broke failed: disk full"):
        run_showing(["sh", "-c", "echo 'disk full'; exit 3"], "broke", 30, lambda _line: None)
    with pytest.raises(ToolError, match="stopped after"):
        run_showing(["sleep", "5"], "slow", 0.2, lambda _line: None)
