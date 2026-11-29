"""What every tool shares: which files to work on, where results go (never over anything), running an engine.

The house rules for all tools:
- The original is never touched, and no existing file is ever overwritten: a taken name becomes "name (2).ext".
- A result appears only when it is complete: engines write to a hidden ".partial" file first.
- One bad file in a batch doesn't stop the rest; the summary says what failed and why.
- Re-running a folder skips files already done.
"""
from __future__ import annotations

import collections
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path


class ToolError(Exception):
    """Something the person can act on. Printed as one line, without a traceback."""


@dataclass(frozen=True)
class Selection:
    """What a run works on, and the named paths it can't (reported per file; the rest still runs)."""
    files: list[Path]
    rejected: list[tuple[Path, str]] = field(default_factory=list)


def collect(paths: Iterable[Path], accepts: frozenset[str], skip: Callable[[Path], bool]) -> Selection:
    """The files to work on: each file given, plus the supported files directly inside each folder given.

    `accepts` holds lower-case suffixes (".jpg"). `skip` drops a folder's files that shouldn't be redone, such as
    the tool's own earlier results. A named file that is missing or unsupported is rejected on its own, so one bad
    file in a Finder selection doesn't stop the others. Raises ToolError only when there is nothing at all to do.
    """
    selection = Selection([], [])
    for path in paths:
        if path.is_dir():
            selection.files.extend(sorted(p for p in path.iterdir() if p.is_file() and not p.name.startswith(".")
                                          and p.suffix.lower() in accepts and not skip(p)))
        elif path.is_file():
            if path.suffix.lower() in accepts:
                selection.files.append(path)
            else:
                selection.rejected.append((path, f"not a file this tool takes ({' '.join(sorted(accepts))})"))
        else:
            selection.rejected.append((path, "no such file or folder"))
    if not selection.files and not selection.rejected:
        raise ToolError("nothing to do: no files here that still need it")
    return selection


def base_name(src: Path, accepts: frozenset[str], result_suffix: Callable[[Path], str]) -> str:
    """The name results are built from: the stem, or stem plus extension when the same folder holds another file
    with that stem whose result would end the same way (a.jpg and a.png must not share "a@4x.png", or one would be
    skipped as done; report.docx and report.pdf don't clash when each keeps its own extension)."""
    mine = result_suffix(src)
    twins = [p for p in src.parent.glob(f"{glob_escape(src.stem)}.*")
             if p != src and p.stem == src.stem and p.suffix.lower() in accepts and result_suffix(p) == mine]
    return f"{src.stem}-{src.suffix.lower().lstrip('.')}" if twins else src.stem


def glob_escape(text: str) -> str:
    return "".join(f"[{c}]" if c in "*?[" else c for c in text)


def free_name(target: Path) -> Path:
    """`target` if nothing is there yet, else the first free "name (2).ext", "name (3).ext", ..."""
    if not target.exists():
        return target
    n = 2
    while (candidate := target.with_name(f"{target.stem} ({n}){target.suffix}")).exists():
        n += 1
    return candidate


def partial_for(final: Path) -> Path:
    """A hidden working file next to the result, keeping its extension so engines pick the right format."""
    return final.with_name(f".{final.stem}.partial{final.suffix}")


def settle(partial: Path, target: Path) -> Path:
    """Move a finished working file to the first free name for `target`, never replacing anything.

    A hard link refuses to replace a file, even one that appeared a moment ago. Drives without hard links (exFAT
    and network shares) instead reserve the name with an exclusive create, then move into it.
    """
    while True:
        final = free_name(target)
        try:
            os.link(partial, final)
        except FileExistsError:
            continue
        except OSError:
            try:
                os.close(os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            except FileExistsError:
                continue
            try:
                os.replace(partial, final)  # replaces only the empty placeholder reserved just above
            except BaseException:  # a failed move or Ctrl-C must not leave an empty "result" that looks done
                final.unlink(missing_ok=True)
                raise
            return final
        partial.unlink()
        return final


def produce(target: Path, make: Callable[[Path], None]) -> Path:
    """Run `make(working_file)` and turn its output into the result. Cleans up the working file if anything fails."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = partial_for(target)
    partial.unlink(missing_ok=True)
    try:
        make(partial)
        if not partial.exists() or partial.stat().st_size == 0:
            raise ToolError("the engine finished but wrote nothing")
        return settle(partial, target)
    finally:
        partial.unlink(missing_ok=True)


def run(command: list[str], what: str, timeout_s: float) -> None:
    """Run an engine; on failure, a ToolError with the engine's own last words. A stuck engine is stopped after
    `timeout_s`, so no tool (or Finder action) can hang forever."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{what} was stopped after {timeout_s / 60:.0f} minutes without finishing") from None
    if result.returncode != 0:
        lines = [line for line in (result.stderr or result.stdout).strip().splitlines() if line.strip()]
        raise ToolError(f"{what} failed: {lines[-1] if lines else f'exit code {result.returncode}'}")


def run_showing(command: list[str], what: str, timeout_s: float, percent: Callable[[str], float | None]) -> None:
    """`run`, for engines that take minutes: the percentage they report is shown as it goes (on a terminal), so a
    long job visibly moves. `percent` reads it from one line of the engine's output, or returns None."""
    show = sys.stderr.isatty()
    tail: collections.deque[str] = collections.deque(maxlen=12)
    shown = -1
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace") as process:
        stopped = threading.Event()

        def stop() -> None:  # a stuck engine is stopped, even a silent one
            stopped.set()
            process.kill()

        timer = threading.Timer(timeout_s, stop)
        timer.start()
        try:
            assert process.stdout is not None
            for line in process.stdout:
                tail.append(line.strip())
                value = percent(line)
                if value is not None and show and int(value) != shown:
                    shown = max(0, min(100, int(value)))
                    print(f"\r  {what}: {shown}%", end="", file=sys.stderr, flush=True)
            code = process.wait()
        finally:
            timer.cancel()
    if shown >= 0:
        print("\r" + " " * (len(what) + 10) + "\r", end="", file=sys.stderr, flush=True)
    if stopped.is_set():
        raise ToolError(f"{what} was stopped after {timeout_s / 60:.0f} minutes without finishing")
    if code != 0:
        lines = [line for line in tail if line]
        raise ToolError(f"{what} failed: {lines[-1] if lines else f'exit code {code}'}")


def batch(selection: Selection, work: Callable[[Path], Path]) -> int:
    """Run `work` on each file, print one line per file and a summary for several. Exit code 1 if any failed.

    A file problem the engines don't phrase themselves (a full or read-only drive) is reported for that file too.
    """
    failed = len(selection.rejected)
    for path, reason in selection.rejected:
        print(f"✗ {path.name}: {reason}", file=sys.stderr)
    for path in selection.files:
        try:
            result = work(path)
        except ToolError as error:
            failed += 1
            print(f"✗ {path.name}: {error}", file=sys.stderr)
        except OSError as error:
            failed += 1
            print(f"✗ {path.name}: {error.strerror or error}", file=sys.stderr)
        except Exception as error:  # noqa: BLE001 - a damaged or locked file mustn't stop the rest of the batch
            failed += 1
            print(f"✗ {path.name}: couldn't be read ({type(error).__name__}: {error})", file=sys.stderr)
        else:
            print(f"✓ {path.name} → {result.name}" + ("" if result.parent == path.parent else f"  ({result.parent})"))
    total = len(selection.files) + len(selection.rejected)
    if total > 1:
        print(f"{total - failed} done" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0
