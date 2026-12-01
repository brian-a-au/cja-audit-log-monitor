"""Check that the README that PyPI shows has no relative link and no relative image.

PyPI shows the long description from the package metadata, with no base URL of the
repository. A link such as ``docs/cli.md`` or an image such as ``docs/showcase.png`` then
points into pypi.org and is broken. Every link and image target must be an anchor in the
same page (``#...``) or an absolute URL with the scheme ``https``, ``http`` or ``mailto``.

The check reads the long description inside each built wheel (``METADATA``) and source
package (``PKG-INFO``), or a Markdown file as it is. A CommonMark parser (markdown-it-py)
reads the Markdown, so code blocks, code spans and escaped brackets are not taken for
links. ``html.parser`` reads the ``href`` and ``src`` values of the HTML in it. The check
makes no network call.

Usage:
    uv run --locked --extra dev python scripts/check_pypi_readme_links.py \
        dist/packages/*.whl dist/packages/*.tar.gz
    uv run --locked --extra dev python scripts/check_pypi_readme_links.py README.md
"""

from __future__ import annotations

import argparse
import sys
import tarfile
import zipfile
from email import policy
from email.parser import Parser
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

ABSOLUTE_SCHEMES = {"https", "http", "mailto"}
ASCII_WHITESPACE = " \t\n\f\r"


def allowed(target: str) -> bool:
    """An anchor in the same page, or an absolute https, http or mailto URL."""
    target = target.strip(ASCII_WHITESPACE)
    if target.startswith("#"):
        return True
    parts = urlsplit(target)
    scheme = parts.scheme.lower()
    if scheme not in ABSOLUTE_SCHEMES:
        return False
    return scheme == "mailto" or bool(parts.netloc)


class _HTMLTargets(HTMLParser):
    """The href and src values of the HTML tags in a piece of HTML, with their lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src") and value is not None:
                self.found.append((self.getpos()[0], value))

    handle_startendtag = handle_starttag


def _html_targets(html: str, first_line: int) -> list[tuple[int, str]]:
    parser = _HTMLTargets()
    parser.feed(html)
    parser.close()
    return [(first_line + line - 1, target) for line, target in parser.found]


def targets(markdown: str) -> list[tuple[int, str]]:
    """Every link, image, reference and HTML href or src target, with its line number."""
    env: dict = {}
    tokens = MarkdownIt("commonmark").parse(markdown, env)
    found: list[tuple[int, str]] = []
    for token in tokens:
        line = token.map[0] + 1 if token.map else 0
        if token.type == "html_block":
            found += _html_targets(token.content, line)
        for child in token.children or []:
            if child.type == "link_open":
                found.append((line, str(child.attrs.get("href", ""))))
            elif child.type == "image":
                found.append((line, str(child.attrs.get("src", ""))))
            elif child.type == "html_inline":
                found += _html_targets(child.content, line)
    for reference in env.get("references", {}).values():
        line = reference["map"][0] + 1 if reference.get("map") else 0
        found.append((line, reference["href"]))
    return found


def bad_targets(markdown: str) -> list[tuple[int, str]]:
    """Each target that is not allowed, with its line number, in line order."""
    return sorted((line, target) for line, target in targets(markdown) if not allowed(target))


def _description(data: bytes, source: Path) -> str:
    """The long description in metadata bytes, which must be UTF-8 and Markdown."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{source}: the metadata is not UTF-8 ({error})") from None
    message = Parser(policy=policy.default).parsestr(text)
    kind = str(message.get("Description-Content-Type", "")).split(";")[0].strip().lower()
    if kind != "text/markdown":
        raise ValueError(
            f"{source}: the long description is {kind or 'of no type'!r}, not text/markdown"
        )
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
            return _description(archive.read(names[0]), path)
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
            return _description(extracted.read(), path)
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
            f"{path}:{line}: {target!r} is not an anchor or an https, http or mailto URL"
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
    print(f"Every link and image is an anchor or an absolute URL in {len(args.paths)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
