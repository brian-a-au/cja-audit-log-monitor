"""Check that the README that PyPI shows has no relative link and no relative image.

PyPI shows the long description from the package metadata, with no base URL of the
repository. A link such as ``docs/cli.md`` or an image such as ``docs/showcase.png`` then
points into pypi.org and is broken. Every link and image target must be an absolute
``https://`` URL or an anchor in the same page (``#...``).

The check reads the long description inside each built wheel (``METADATA``) and source
package (``PKG-INFO``), or a Markdown file as it is. It makes no network call.

Usage:
    python scripts/check_pypi_readme_links.py dist/packages/*.whl dist/packages/*.tar.gz
    python scripts/check_pypi_readme_links.py README.md

It uses only the standard library.
"""

from __future__ import annotations

import argparse
import re
import sys
import tarfile
import zipfile
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path

FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"(`+).*?\1")
# The target of an inline link or image: ](target) or ](<target>), with an optional title.
INLINE_TARGET = re.compile(r"\]\(\s*(?:<([^>\n]*)>|([^\s)]*))")
# The target of a reference definition: [label]: target
REFERENCE_TARGET = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(?:<([^>\n]*)>|(\S+))")


def allowed(target: str) -> bool:
    """An absolute https:// URL or an anchor in the same page."""
    return target.startswith(("https://", "#"))


class _HTMLTargets(HTMLParser):
    """The href and src values of the HTML tags in the text, with their lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src") and value is not None:
                self.found.append((self.getpos()[0], value))

    handle_startendtag = handle_starttag


def _prose(markdown: str) -> list[str]:
    """The lines, with fenced code blocks emptied and inline code removed."""
    lines = []
    fence = ""
    for line in markdown.splitlines():
        match = FENCE.match(line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = ""
            lines.append("")
        elif match:
            fence = match.group(1)
            lines.append("")
        else:
            lines.append(INLINE_CODE.sub("", line))
    return lines


def bad_targets(markdown: str) -> list[tuple[int, str]]:
    """Each link or image target that is not allowed, with its line number."""
    lines = _prose(markdown)
    found: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        for match in INLINE_TARGET.finditer(line):
            found.append((number, match.group(1) if match.group(1) is not None else match[2]))
        match = REFERENCE_TARGET.match(line)
        if match:
            found.append((number, match.group(1) if match.group(1) is not None else match[2]))
    html = _HTMLTargets()
    html.feed("\n".join(lines))
    html.close()
    found += html.found
    return sorted((number, target) for number, target in found if not allowed(target))


def _payload(data: bytes, source: Path) -> str:
    message = BytesParser(policy=policy.default).parsebytes(data)
    payload = message.get_payload()
    if not isinstance(payload, str) or not payload.strip():
        raise ValueError(f"{source}: the metadata has no long description")
    return payload


def long_description(path: Path) -> str:
    """The long description in a wheel or a source package, or a Markdown file as it is."""
    if path.suffix.lower() == ".md":
        return path.read_text(encoding="utf-8")
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
            if len(names) != 1:
                raise ValueError(f"{path}: {len(names)} METADATA files, not 1")
            return _payload(archive.read(names[0]), path)
    if path.name.endswith(".tar.gz"):
        with tarfile.open(path, mode="r:gz") as archive:
            members = [
                m
                for m in archive.getmembers()
                if m.name.count("/") == 1 and m.name.endswith("/PKG-INFO")
            ]
            if len(members) != 1:
                raise ValueError(f"{path}: {len(members)} top-level PKG-INFO files, not 1")
            extracted = archive.extractfile(members[0])
            if extracted is None:
                raise ValueError(f"{path}: PKG-INFO is not a file")
            return _payload(extracted.read(), path)
    raise ValueError(f"{path}: not a wheel, a .tar.gz source package or a Markdown file")


def problems(paths: list[Path]) -> list[str]:
    """One line for each file that cannot be read and for each target that is not allowed."""
    found = []
    for path in paths:
        try:
            text = long_description(path)
        except (OSError, UnicodeDecodeError, ValueError, tarfile.TarError, zipfile.BadZipFile) as e:
            found.append(str(e))
            continue
        found += [
            f"{path}:{line}: {target!r} is not an https:// URL or an anchor"
            for line, target in bad_targets(text)
        ]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "paths", nargs="+", type=Path, help="wheels, source packages or Markdown files"
    )
    args = parser.parse_args(argv)
    found = problems(args.paths)
    if found:
        print("The README that PyPI shows has links or images that do not work there:")
        for line in found:
            print(f"  {line}")
        return 1
    print(f"Every link and image is an https:// URL or an anchor in {len(args.paths)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
