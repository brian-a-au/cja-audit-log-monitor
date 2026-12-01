"""Check that every file that states the tool's own version states the same one.

The version is set in ``pyproject.toml``. These files repeat it and must always equal it:

- ``known-differences.json``, as ``tool_version``
- ``uv.lock``, as the version of the project's own package

Usage:
    python scripts/check_version_sync.py [--root DIR]

It uses only the standard library, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def project(root: Path) -> tuple[str, str]:
    """The name and the version in pyproject.toml."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["name"], data["project"]["version"]


def repeated_versions(root: Path, name: str) -> dict[str, str | None]:
    """Each file that repeats the version, with the version it states, or None if none."""
    found: dict[str, str | None] = {}
    known = json.loads((root / "known-differences.json").read_text(encoding="utf-8"))
    found["known-differences.json (tool_version)"] = known.get("tool_version")
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    own = [p for p in lock.get("package", []) if p.get("name") == name]
    found[f"uv.lock (package {name})"] = own[0].get("version") if len(own) == 1 else None
    return found


def problems(root: Path) -> list[str]:
    """One line for each file whose version differs from pyproject.toml. Empty when all agree."""
    name, version = project(root)
    return [
        f"{where} states {stated!r}, but pyproject.toml states {version!r}"
        for where, stated in repeated_versions(root, name).items()
        if stated != version
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="the repository folder")
    args = parser.parse_args(argv)
    try:
        found = problems(args.root)
    except (OSError, ValueError, KeyError) as error:
        print(f"The version files could not be read: {error!r}")
        return 1
    if found:
        print("The version files do not agree:")
        for line in found:
            print(f"  {line}")
        return 1
    print(f"The version files agree: {project(args.root)[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
