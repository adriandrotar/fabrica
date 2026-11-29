"""What a tool is to the `fabrica` command: its name, a line about it, an example, what it needs, and how it runs."""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Tool:
    name: str
    summary: str  # one line for the overview: what it does, in plain words
    example: str  # one command that shows it
    usage: str  # the --help text: examples, then anything worth knowing
    engines: tuple[str, ...]  # keys of fabrica.engines.ENGINES it can use
    models: tuple[str, ...]  # keys of fabrica.models.MODELS it may download
    arguments: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace], int]
