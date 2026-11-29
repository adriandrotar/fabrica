# Contributing

Fabrica is young, so the most useful thing you can do is use it on your own files and say what happened.

## Reporting a problem

Open an issue with the bug template. What makes a problem fixable:

- the command you ran (or the Finder action and what you picked) and its full output;
- for a Finder action, the end of `~/Library/Logs/Fabrica.log`;
- what the file is (type, size, where it came from), and the file itself if you can share it;
- your OS, Python version and the output of `fabrica doctor`.

A private file can't be shared, but a small file that shows the same thing is worth a lot.

## Changing the code

```sh
git clone https://github.com/adriandrotar/fabrica && cd fabrica
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest -q
```

All three must pass; CI runs them on macOS and Linux. Add a test for a bug you fix, and check it fails without the
fix. Keep changes small and focused, and match the style around them. For a new tool, open an issue first: Fabrica
only takes tools that macOS and Linux don't already have, built on an open-source engine.

The house rules every tool keeps (`fabrica/core.py`): the original is never touched, nothing is overwritten, a
result appears only once it's complete, one bad file doesn't stop a batch, and running a folder again only does
what's new.

How it fits together: `cli.py` is the `fabrica` command and `doctor`, `core.py` the house rules, `engines.py` finds
the programs tools use and says how to install them, `models.py` downloads and checks the AI models, `speech.py`
is shared by `transcribe` and `subtitles`, `finder.py` and `assets/helper.swift` are the Finder menu, and each tool
lives in `tools/`.
