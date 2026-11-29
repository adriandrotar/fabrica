"""The `fabrica` command: `fabrica TOOL …` runs a tool, `fabrica` alone shows them, `fabrica doctor` checks them."""
from __future__ import annotations

import argparse
import os
import platform
import sys

from fabrica import __version__, finder
from fabrica.core import ToolError
from fabrica.engines import ENGINES, MAC, find, install_line
from fabrica.models import MODELS, NOT_HERE, ready
from fabrica.tool import Tool
from fabrica.tools import clean, compress, convert, cutout, ocr, subtitles, transcribe, upscale, voice

ORDER = (convert, compress, clean, upscale, cutout, ocr, transcribe, subtitles, voice)
TOOLS: dict[str, Tool] = {module.TOOL.name: module.TOOL for module in ORDER}

TAGLINE = "File tools that run on your own computer. Nothing is uploaded, nothing is overwritten."


def styled() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def bold(text: str) -> str:
    return f"\033[1m{text}\033[0m" if styled() else text


def dim(text: str) -> str:
    return f"\033[2m{text}\033[0m" if styled() else text


def overview() -> str:
    width = max(len(name) for name in TOOLS)
    says = max(len(tool.summary) for tool in TOOLS.values())
    lines = [f"{bold('Fabrica')} {dim(__version__)}  {TAGLINE}", ""]
    for tool in TOOLS.values():
        lines.append(f"  {bold(tool.name.ljust(width))}  {tool.summary.ljust(says)}  {dim(tool.example)}")
    pad = width + says + 2
    lines += ["", f"  {'fabrica TOOL --help'.ljust(pad)}  {dim('more about one tool')}",
              f"  {'fabrica doctor'.ljust(pad)}  {dim('what is installed, and what each tool still needs')}"]
    if MAC:
        lines.append(f"  {'fabrica finder install'.ljust(pad)}  {dim('the tools in Finder’s right-click menu')}")
    return "\n".join(lines)


def doctor() -> int:
    system = "macOS" if MAC else platform.system()
    print(f"{bold('Fabrica')} {__version__} on {system}, Python {platform.python_version()}\n")
    print(bold("Engines"))
    missing = []
    names = max(len(e.name) for e in ENGINES.values())
    does = max(len(e.does) for e in ENGINES.values())
    for key, engine in ENGINES.items():
        where = find(key)
        if where is None:
            missing.append(key)
        mark = "✓" if where else "✗"
        print(f"  {mark} {engine.name.ljust(names)}  {engine.does.ljust(does)}  {dim(where or engine.install())}")
    used = [(MODELS[key], [t.name for t in TOOLS.values() if key in t.models]) for key in MODELS
            if any(key in t.models for t in TOOLS.values())]
    if used:
        print(f"\n{bold('Models')} {dim('(each downloads the first time a tool needs it)')}")
        width = max(len(model.name) for model, _ in used)
        for model, tools in used:
            state = "downloaded" if ready(model) else f"for {', '.join(tools)}"
            print(f"  {'✓' if ready(model) else '·'} {model.name.ljust(width)}  {model.size().rjust(6)}  {dim(state)}")
    print(f"\n{bold('Tools')}")
    for tool in TOOLS.values():
        lacking = [ENGINES[key].name for key in tool.engines if key in missing]
        unavailable = [NOT_HERE[key] for key in tool.models if key in NOT_HERE]
        if unavailable:
            print(f"  ✗ {tool.name.ljust(12)} not available on this computer: {unavailable[0]}")
            continue
        state = "ready" if not lacking else (
            f"works for what's installed; needs {', '.join(lacking)} for the rest" if len(lacking) < len(tool.engines)
            else f"needs {', '.join(lacking)}")
        print(f"  {'✓' if not lacking else '·'} {tool.name.ljust(12)} {state}")
    if missing:
        print(f"\nTo install what's missing:\n  {install_line(missing)}")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="fabrica", description=TAGLINE, add_help=True)
    root.add_argument("--version", action="version", version=f"fabrica {__version__}")
    tools = root.add_subparsers(dest="tool", metavar="TOOL")
    tools.add_parser("doctor", help="what is installed, and what each tool still needs")
    finder_menu = tools.add_parser("finder", help="add Fabrica to Finder's right-click menu (macOS): install | remove")
    finder_menu.add_argument("words", nargs=argparse.REMAINDER)
    for tool in TOOLS.values():
        sub = tools.add_parser(tool.name, help=tool.summary, description=f"{tool.summary}.", epilog=tool.usage,
                               formatter_class=argparse.RawDescriptionHelpFormatter)
        tool.arguments(sub)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.tool is None:
            print(overview())
            return 0
        if args.tool == "doctor":
            return doctor()
        if args.tool == "finder":
            return finder.main(args.words)
        return TOOLS[args.tool].run(args)
    except ToolError as error:
        print(f"✗ {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
