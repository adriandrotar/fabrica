"""Fabrica in Finder's right-click menu (macOS): Quick Actions, a small helper app, and what they run.

    fabrica finder install      adds the Quick Actions and builds the helper (needs Apple's command line tools)
    fabrica finder remove       takes them away again

Each Quick Action shows only for files it can handle, with its own icon. Where there's a choice (which format, how
big) a native dialog asks; at the end a notification says how it went, and clicking it shows the result in Finder.
Everything a run prints goes to ~/Library/Logs/Fabrica.log.
"""
from __future__ import annotations

import json
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from fabrica.core import ToolError
from fabrica.engines import MAC
from fabrica.tools.convert import normalise, targets

SERVICES = Path.home() / "Library" / "Services"
SUPPORT = Path.home() / "Library" / "Application Support" / "Fabrica"
HELPER_APP = SUPPORT / "Fabrica.app"
HELPER = HELPER_APP / "Contents" / "MacOS" / "Fabrica"
LOG = Path.home() / "Library" / "Logs" / "Fabrica.log"
BUNDLE_PREFIX = "Fabrica · "  # the Quick Actions' file names, so `remove` only ever touches Fabrica's own
BUNDLE_ID = "com.adriandrotar.fabrica"
FINDER_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"  # Finder starts actions bare


@dataclass(frozen=True)
class Action:
    key: str  # what `fabrica finder run` is told
    title: str  # what the menu shows
    file_types: tuple[str, ...]  # which files it appears for (Uniform Type Identifiers)
    icon: str  # an AppKit template image: drawn in the menu's own colours, light and dark


OFFICE_TYPES = ("org.openxmlformats.wordprocessingml.document", "org.openxmlformats.spreadsheetml.sheet",
                "org.openxmlformats.presentationml.presentation")
SIZES = (("25 MB · email", "25MB"), ("10 MB", "10MB"), ("5 MB", "5MB"), ("2 MB", "2MB"), ("1 MB", "1MB"),
         ("500 KB", "500KB"))

ACTIONS = (
    Action("convert", "Convert…", ("public.item",), "NSTouchBarRefreshTemplate"),
    Action("compress", "Compress…", ("public.movie", "public.image", "com.adobe.pdf"),
           "NSTouchBarExitFullScreenTemplate"),
    Action("clean", "Remove Hidden Data", ("public.jpeg", "public.png", "org.webmproject.webp", "public.movie",
                                           "public.audio", "com.adobe.pdf", *OFFICE_TYPES),
           "NSTouchBarGetInfoTemplate"),
    Action("upscale", "Upscale…", ("public.image",), "NSTouchBarEnterFullScreenTemplate"),
    Action("ocr", "Make Searchable", ("public.image", "com.adobe.pdf"), "NSTouchBarSearchTemplate"),
    Action("transcribe", "Transcribe", ("public.audiovisual-content",), "NSTouchBarAudioInputTemplate"),
    Action("subtitles", "Add Subtitles…", ("public.movie",), "NSTouchBarTextBoxTemplate"),
    Action("voice", "Clean Up Voice", ("public.audiovisual-content",), "NSTouchBarAudioOutputVolumeHighTemplate"),
)


# ---------- installing ----------

def swift_compiler() -> str:
    found = shutil.which("swiftc")
    if found is None:
        result = subprocess.run(["xcrun", "--find", "swiftc"], capture_output=True, text=True, check=False)
        found = result.stdout.strip() if result.returncode == 0 else None
    if not found:
        raise ToolError("building Fabrica's helper needs Apple's command line tools: xcode-select --install")
    return found


def build_helper() -> None:
    """Compile the helper on this Mac and wrap it as Fabrica.app (ad-hoc signed: it never leaves this Mac)."""
    with resources.as_file(resources.files("fabrica").joinpath("assets", "helper.swift")) as source, \
            tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        binary = work / "Fabrica"
        done = subprocess.run([swift_compiler(), "-O", str(source), "-o", str(binary)], capture_output=True,
                              text=True, check=False)
        if done.returncode != 0:
            raise ToolError(f"couldn't build the helper: {(done.stderr.strip().splitlines() or ['?'])[-1]}")
        app = work / "Fabrica.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Resources").mkdir()
        shutil.copy2(binary, app / "Contents" / "MacOS" / "Fabrica")
        make_icon(binary, work, app / "Contents" / "Resources" / "AppIcon.icns")
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": BUNDLE_ID, "CFBundleName": "Fabrica", "CFBundleDisplayName": "Fabrica",
            "CFBundleExecutable": "Fabrica", "CFBundleIconFile": "AppIcon", "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1", "LSMinimumSystemVersion": "13.0",
            "LSUIElement": True}))
        subprocess.run(["codesign", "--force", "--sign", "-", str(app)], capture_output=True, check=True)
        SUPPORT.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(HELPER_APP, ignore_errors=True)
        shutil.move(str(app), HELPER_APP)
    # Tell Launch Services about it, so notifications show its name and icon straight away.
    subprocess.run(["/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/"
                    "lsregister", "-f", str(HELPER_APP)], capture_output=True, check=False)


def make_icon(helper: Path, work: Path, icns: Path) -> None:
    png = work / "icon.png"
    if subprocess.run([str(helper), "icon", str(png)], capture_output=True, check=False).returncode != 0:
        raise ToolError("the helper couldn't draw its icon")
    iconset = work / "AppIcon.iconset"
    iconset.mkdir()
    for px in (16, 32, 128, 256, 512):
        for scale, name in ((1, f"icon_{px}x{px}.png"), (2, f"icon_{px}x{px}@2x.png")):
            subprocess.run(["sips", "-z", str(px * scale), str(px * scale), str(png), "--out", str(iconset / name)],
                           capture_output=True, check=True)
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns)], capture_output=True, check=True)


def stable_python(executable: str) -> str:
    """The Python that runs Fabrica, by a path that survives upgrades. Under Homebrew that's the formula's opt link,
    not its versioned Cellar folder, which `brew upgrade` deletes (and every Quick Action with it)."""
    parts = Path(executable).parts
    if "Cellar" in parts and len(parts) > parts.index("Cellar") + 3:
        at = parts.index("Cellar")
        opt = Path(*parts[:at], "opt", parts[at + 1], *parts[at + 3:])
        if opt.exists():
            return str(opt)
    return executable


def script(action: Action) -> str:
    python = shlex.quote(stable_python(sys.executable))
    return f'export PATH="{FINDER_PATH}"\nexec {python} -m fabrica finder run {action.key} "$@"\n'


def info_plist(action: Action) -> dict[str, object]:
    return {"NSServices": [{
        "NSMenuItem": {"default": action.title},
        "NSMessage": "runWorkflowAsService",
        "NSSendFileTypes": list(action.file_types),
        "NSRequiredContext": {"NSApplicationIdentifier": "com.apple.finder"},
        "NSIconName": action.icon,
    }]}


def document(action: Action) -> dict[str, object]:
    """Automator's workflow document: one "Run Shell Script" action receiving the files as arguments."""
    text = {"Container": "List", "Types": ["com.apple.cocoa.string"]}
    run_shell_script = {
        "ActionBundlePath": "/System/Library/Automator/Run Shell Script.action",
        "ActionName": "Run Shell Script",
        "ActionParameters": {"COMMAND_STRING": script(action), "CheckedForUserDefaultShell": True,
                             "inputMethod": 1, "shell": "/bin/zsh", "source": ""},
        "AMAccepts": {**text, "Optional": True},
        "AMActionVersion": "2.0.3",
        "AMApplication": ["Automator"],
        "AMParameterProperties": {k: {} for k in ("COMMAND_STRING", "CheckedForUserDefaultShell", "inputMethod",
                                                  "shell", "source")},
        "AMProvides": text,
        "BundleIdentifier": "com.apple.RunShellScript",
        "CFBundleVersion": "2.0.3",
        "CanShowSelectedItemsWhenRun": False,
        "CanShowWhenRun": True,
        "Category": ["AMCategoryUtilities"],
        "Class Name": "RunShellScriptAction",
        "InputUUID": str(uuid.uuid4()).upper(),
        "OutputUUID": str(uuid.uuid4()).upper(),
        "UUID": str(uuid.uuid4()).upper(),
        "UnlocalizedApplications": ["Automator"],
        "isViewVisible": 1,
    }
    return {
        "AMApplicationBuild": "534", "AMApplicationVersion": "2.10", "AMDocumentVersion": "2",
        "actions": [{"action": run_shell_script, "isViewVisible": 1}],
        "connectors": {},
        "workflowMetaData": {
            "applicationBundleIDsByPath": {}, "applicationPaths": [],
            "inputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "outputTypeIdentifier": "com.apple.Automator.nothing",
            "presentationMode": 15, "processesInput": False,
            "serviceInputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "serviceOutputTypeIdentifier": "com.apple.Automator.nothing",
            "serviceProcessesInput": False, "systemImageName": action.icon,
            "useAutomaticInputType": False, "workflowTypeIdentifier": "com.apple.Automator.servicesMenu",
        },
    }


def bundle_path(action: Action, folder: Path) -> Path:
    return folder / f"{BUNDLE_PREFIX}{action.title.rstrip('…')}.workflow"


def install_actions(folder: Path) -> list[Path]:
    made = []
    remove_actions(folder)  # actions renamed or dropped since an earlier install go too
    for action in ACTIONS:
        contents = bundle_path(action, folder) / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps(info_plist(action)))
        (contents / "document.wflow").write_bytes(plistlib.dumps(document(action)))
        made.append(contents.parent)
    return made


def remove_actions(folder: Path) -> list[Path]:
    gone = [p for p in folder.glob(f"{BUNDLE_PREFIX}*.workflow") if p.is_dir()]
    for path in gone:
        shutil.rmtree(path)
    return gone


def refresh_menus() -> None:
    """Ask macOS to re-read the services list, so the actions show up without logging out."""
    subprocess.run(["/System/Library/CoreServices/pbs", "-update"], check=False, capture_output=True)


def install() -> int:
    build_helper()
    made = install_actions(SERVICES)
    refresh_menus()
    print("Fabrica is in Finder's right-click menu, under Quick Actions:")
    for action in ACTIONS:
        print(f"  {action.title}")
    print(f"\n{len(made)} actions; the helper app is in {HELPER_APP.parent}.")
    print("\nmacOS adds new Quick Actions switched off. Turn on the ones you want in System Settings → General →\n"
          "Login Items & Extensions → Finder (opening it now).\n")
    subprocess.run(["open", "x-apple.systempreferences:com.apple.ExtensionsPreferences"], capture_output=True,
                   check=False)
    print("Fabrica tells you how each action went with a notification. If macOS asks now, allow it.")
    welcome = subprocess.run([str(HELPER), "welcome", "Fabrica is in your Finder menu",
                              "Right-click a file → Quick Actions"], capture_output=True, timeout=320, check=False)
    if welcome.returncode != 0:
        print("Notifications from Fabrica are off, so actions use macOS's plain ones. To see Fabrica's (and click\n"
              "them to show the result): System Settings → Notifications → Fabrica → Allow Notifications.")
    return 0


def remove() -> int:
    gone = remove_actions(SERVICES)
    shutil.rmtree(HELPER_APP, ignore_errors=True)
    refresh_menus()
    print(f"Removed Fabrica's {len(gone)} Quick Actions and its helper.")
    return 0


# ---------- running, from Finder ----------

def notify(title: str, message: str, reveal: Path | None) -> None:
    """A notification under Fabrica's name and icon; macOS's plain one if the helper can't (not allowed, missing).
    Text goes in as arguments, never into a script, so file names can't break it."""
    if HELPER.exists():
        try:
            if subprocess.run([str(HELPER), "notify", title, message, *([str(reveal)] if reveal else [])],
                              capture_output=True, timeout=150, check=False).returncode == 0:
                return
        except (subprocess.TimeoutExpired, OSError):
            pass
    subprocess.run(["osascript", "-e", "on run argv", "-e",
                    "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                    title, message], capture_output=True, check=False)


def ask(title: str, message: str, button: str, fields: list[tuple[str, list[str], int]]) -> list[str] | None:
    """A native dialog with one menu per field; the chosen options, or None if cancelled."""
    question = {"title": title, "message": message, "button": button,
                "fields": [{"label": label, "options": options, "chosen": chosen}
                           for label, options, chosen in fields]}
    if not HELPER.exists():
        raise ToolError("Fabrica's helper is missing: run `fabrica finder install` again")
    result = subprocess.run([str(HELPER), "ask", json.dumps(question)], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.rstrip("\n").split("\n")


def shared_targets(files: list[Path]) -> list[str]:
    """The formats that suit all the files, in convert's usual order: each file can become it or already is it
    (a HEIC and a PNG can both end up PNG), and at least one of them needs converting."""
    def fits(path: Path) -> list[str]:
        own = normalise(path.suffix)
        return [own, *targets(path.suffix)] if targets(path.suffix) else []

    order = list(dict.fromkeys(fmt for path in files for fmt in targets(path.suffix)))
    return [fmt for fmt in order if all(fmt in fits(path) for path in files)]


@dataclass(frozen=True)
class Outcome:
    code: int
    made: list[Path]  # the results
    failed: list[str]  # "name: reason" for each file that failed
    notes: list[str]  # what a tool adds about each file ("photo.jpg: removed GPS location")


def run_tool(tool: str, args: list[str]) -> Outcome:
    """Run a tool as the terminal would, log everything it says, and read back what it made."""
    result = subprocess.run([sys.executable, "-m", "fabrica", tool, *args], capture_output=True, text=True,
                            check=False)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {tool} {shlex.join(args)}\n"
                  f"{(result.stdout + result.stderr).strip()}\n")
    made, failed, notes = [], [], []
    for line in (result.stdout + result.stderr).splitlines():
        if line.startswith("  ") and ": " in line:
            notes.append(line.strip())
        if line.startswith("✓ ") and " → " in line:
            name, _, rest = line[2:].partition(" → ")
            result_name, _, folder = rest.partition("  (")
            source = next((Path(a) for a in args if Path(a).name == name), None)
            if folder:
                made.append(Path(folder.rstrip(")")) / result_name)
            elif source is not None:
                made.append(source.parent / result_name)
            else:  # the file came from a folder that was selected: the result sits in that folder
                inside = [Path(a) / result_name for a in args if Path(a).is_dir()]
                made.append(next((p for p in inside if p.exists()), inside[0] if inside else Path(result_name)))
        elif line.startswith("✗ "):
            failed.append(line[2:])
    return Outcome(result.returncode, made, failed, notes)


def report(verb: str, outcome: Outcome) -> None:
    """One notification for the whole run. Clicking it shows the (first) result in Finder."""
    first = outcome.made[0] if outcome.made else None
    if not outcome.made and not outcome.failed and outcome.code != 0:
        notify(f"Couldn't {verb.lower()}", "Something went wrong · details in ~/Library/Logs/Fabrica.log", None)
        return
    if outcome.failed and not outcome.made:
        title = f"Couldn't {verb.lower()}"
        message = outcome.failed[0] if len(outcome.failed) == 1 else f"{len(outcome.failed)} files failed"
    elif outcome.failed:
        title = f"{verb}: {len(outcome.made)} done, {len(outcome.failed)} failed"
        message = outcome.failed[0]
    else:
        title = f"{verb}: done"
        message = first.name if first and len(outcome.made) == 1 else f"{len(outcome.made)} files"
        if len(outcome.notes) == 1:
            message += " · " + outcome.notes[0].partition(": ")[2]
    if outcome.failed:
        message += " · details in ~/Library/Logs/Fabrica.log"
    notify(title, message, first)


def what(files: list[Path]) -> str:
    return f"“{files[0].name}”" if len(files) == 1 else f"{len(files)} files"


def run(key: str, names: list[str]) -> int:
    files = [Path(name) for name in names]
    if not files:
        return 0
    if key == "convert":
        options = shared_targets(files)
        if not options:
            notify("Convert", "These files can't become one format together. Try one kind at a time.", None)
            return 1
        chosen = ask(f"Convert {what(files)}", "The originals stay as they are.", "Convert",
                     [("Format:", [fmt.upper() for fmt in options], 0)])
        if chosen is None:
            return 0
        outcome = run_tool("convert", [*names, "--to", chosen[0].lower()])
        report("Convert", outcome)
    elif key == "upscale":
        chosen = ask(f"Upscale {what(files)}", "With AI, on this Mac. The originals stay as they are.", "Upscale",
                     [("Size:", ["2× bigger", "3× bigger", "4× bigger"], 0),
                      ("Made for:", ["Photos", "Drawings and anime"], 0)])
        if chosen is None:
            return 0
        scale = chosen[0][0]
        outcome = run_tool("upscale", [*names, "-s", scale, *(["--art"] if chosen[1].startswith("Drawings") else [])])
        report("Upscale", outcome)
    elif key == "compress":
        chosen = ask(f"Compress {what(files)}", "Each file is made to fit under the size, as sharp as that allows. "
                     "The originals stay as they are.", "Compress", [("Fit under:", [name for name, _ in SIZES], 0)])
        if chosen is None:
            return 0
        size = dict(SIZES)[chosen[0]]
        outcome = run_tool("compress", [*names, "--to", size])
        report("Compress", outcome)
    elif key == "clean":
        outcome = run_tool("clean", names)
        report("Remove hidden data", outcome)
    elif key == "ocr":
        outcome = run_tool("ocr", names)
        report("Make searchable", outcome)
    elif key == "subtitles":
        chosen = ask(f"Add subtitles to {what(files)}", "Captions timed to the words, written on this Mac.", "Add",
                     [("Subtitles:", ["Burned into the video", "As a separate file (.srt)"], 0)])
        if chosen is None:
            return 0
        notify("Adding subtitles…", f"{what(files)}: a long video takes a few minutes. You'll be told when it's done.",
               None)
        outcome = run_tool("subtitles", [*names, *(["--burn"] if chosen[0].startswith("Burned") else [])])
        report("Subtitles", outcome)
    elif key == "voice":
        notify("Cleaning up the voice…", f"{what(files)}: you'll be told when it's done.", None)
        outcome = run_tool("voice", names)
        report("Clean up voice", outcome)
    elif key == "transcribe":
        notify("Transcribing…", f"{what(files)}: a long recording takes a few minutes. You'll be told when it's done.",
               None)
        outcome = run_tool("transcribe", names)
        report("Transcribe", outcome)
    else:
        raise ToolError(f"no such Finder action: {key}")
    return outcome.code


def main(args: list[str]) -> int:
    if not MAC:
        raise ToolError("the Finder menu is for macOS; on Linux, use the fabrica command")
    if args[:1] == ["install"]:
        return install()
    if args[:1] == ["remove"]:
        return remove()
    if args[:1] == ["run"] and len(args) >= 2:
        return run(args[1], args[2:])
    print(__doc__)
    return 2
