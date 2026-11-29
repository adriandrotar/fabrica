import plistlib
import subprocess
from importlib import resources
from pathlib import Path

import pytest

from fabrica import finder
from fabrica.engines import MAC
from fabrica.finder import ACTIONS, Outcome, document, info_plist, install_actions, remove_actions, report, script


def test_each_action_shows_only_for_files_it_can_handle() -> None:
    kinds = {action.key: action.file_types for action in ACTIONS}
    assert kinds["upscale"] == ("public.image",) and kinds["transcribe"] == ("public.audiovisual-content",)
    plist = info_plist(ACTIONS[0])
    service = plist["NSServices"][0]  # type: ignore[index]
    assert service["NSRequiredContext"] == {"NSApplicationIdentifier": "com.apple.finder"}
    assert service["NSIconName"].endswith("Template")


def test_an_action_runs_this_fabrica_with_homebrews_engines_in_reach() -> None:
    text = script(ACTIONS[0])
    assert "/opt/homebrew/bin" in text and "-m fabrica finder run convert" in text and '"$@"' in text
    assert document(ACTIONS[0])["actions"][0]["action"]["ActionParameters"]["COMMAND_STRING"] == text  # type: ignore


def test_installing_twice_and_removing_touch_only_fabricas_own(tmp_path: Path) -> None:
    (tmp_path / "Someone Else.workflow").mkdir()
    install_actions(tmp_path)
    made = install_actions(tmp_path)  # again: replaced, not doubled
    assert len(made) == len(ACTIONS) == len(list(tmp_path.glob("Fabrica · *.workflow")))
    assert plistlib.loads((made[0] / "Contents" / "Info.plist").read_bytes())["NSServices"]
    remove_actions(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["Someone Else.workflow"]


def test_the_picker_offers_only_what_every_file_can_become() -> None:
    assert finder.shared_targets([Path("a.heic"), Path("b.png")])[:3] == ["jpg", "png", "webp"]  # b is already png
    assert "png" not in finder.shared_targets([Path("a.png"), Path("b.png")])  # nothing would change
    assert "mp3" in finder.shared_targets([Path("a.mov"), Path("b.mp4")])
    assert finder.shared_targets([Path("a.mov"), Path("b.docx")]) == []


def test_results_and_failures_are_read_back_from_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Done:
        returncode = 1
        stdout = "✓ a.heic → a.jpg\n✓ b.heic → b.jpg  (/elsewhere)\n2 done, 1 failed\n  a.heic: removed dates\n"
        stderr = "✗ c.heic: damaged\n"

    monkeypatch.setattr(finder, "LOG", tmp_path / "Fabrica.log")
    monkeypatch.setattr("fabrica.finder.subprocess.run", lambda *_a, **_k: Done())
    outcome = finder.run_tool("convert", [str(tmp_path / "a.heic"), "b.heic", "c.heic", "--to", "jpg"])
    assert outcome.made == [tmp_path / "a.jpg", Path("/elsewhere/b.jpg")] and outcome.failed == ["c.heic: damaged"]
    assert outcome.notes == ["a.heic: removed dates"]
    assert "convert" in (tmp_path / "Fabrica.log").read_text()


@pytest.mark.parametrize(("outcome", "title", "message"), [
    (Outcome(0, [Path("/x/a.jpg")], [], []), "Convert: done", "a.jpg"),
    (Outcome(0, [Path("/x/a.jpg")], [], ["a.jpg: removed GPS location"]), "Convert: done", "a.jpg · removed GPS"),
    (Outcome(0, [Path("/x/a.jpg"), Path("/x/b.jpg")], [], []), "Convert: done", "2 files"),
    (Outcome(1, [Path("/x/a.jpg")], ["b.heic: damaged"], []), "Convert: 1 done, 1 failed", "b.heic: damaged · det"),
    (Outcome(1, [], ["b.heic: damaged"], []), "Couldn't convert", "b.heic: damaged · details"),
])
def test_one_notification_says_how_it_went(outcome: Outcome, title: str, message: str,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[tuple[str, str, Path | None]] = []
    monkeypatch.setattr(finder, "notify", lambda t, m, r: said.append((t, m, r)))
    report("Convert", outcome)
    assert said[0][0] == title and said[0][1].startswith(message)
    assert said[0][2] == (outcome.made[0] if outcome.made else None)  # clicking shows the result in Finder


@pytest.mark.skipif(not MAC, reason="the helper is a Mac app")
def test_the_helper_compiles_and_draws_its_icon(tmp_path: Path) -> None:
    source = resources.files("fabrica").joinpath("assets", "helper.swift")
    binary = tmp_path / "Fabrica"
    subprocess.run([finder.swift_compiler(), "-O", str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary), "icon", str(tmp_path / "icon.png")], check=True)
    assert (tmp_path / "icon.png").read_bytes()[:4] == b"\x89PNG"
    assert subprocess.run([str(binary), "ask", "not json"], capture_output=True).returncode == 64


def test_actions_survive_a_homebrew_upgrade(tmp_path: Path) -> None:
    versioned = tmp_path / "Cellar" / "fabrica" / "0.1.1" / "libexec" / "bin" / "python"
    stable = tmp_path / "opt" / "fabrica" / "libexec" / "bin" / "python"
    stable.parent.mkdir(parents=True)
    stable.write_text("")
    assert finder.stable_python(str(versioned)) == str(stable)
    assert finder.stable_python("/Users/a/fabrica/.venv/bin/python") == "/Users/a/fabrica/.venv/bin/python"
