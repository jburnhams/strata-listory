"""The command that runs a script of this repo which imports `app`: the timers run these scripts with the system's Python (the Open Library
detail build needs 3.14), which has none of the app's libraries, so uv gives it strata-python at the range pyproject.toml asks for."""

import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def python() -> list[str]:
    """Run as `[*python(), script, ...]`. Leaves the app's own .venv alone."""
    deps = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["dependencies"]
    need = next(d for d in deps if d.startswith("strata-python"))
    return ["uv", "run", "--no-project", "--python", sys.executable, "--with", need, "python", "-I"]
