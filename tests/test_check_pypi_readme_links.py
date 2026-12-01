"""scripts/check_pypi_readme_links.py: the README that PyPI shows has only links that work there."""

import importlib.util
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_pypi_readme_links.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="scripts/ is not in the sdist")

GOOD = """# Title

[![CI](https://example.com/badge.svg)](https://example.com/ci)
See [the setup](#setup) and <a href="https://example.com/docs">the docs</a>.
<img src="https://example.com/shot.png" alt="shot">

[ref]: https://example.com/ref

Code is not a link: `[x](docs/x.md)`

```markdown
[y](docs/y.md) ![z](z.png)
```

## Setup
"""


@pytest.fixture
def links():
    spec = importlib.util.spec_from_file_location("check_pypi_readme_links", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_https_links_anchors_and_code_pass(links) -> None:
    assert links.bad_targets(GOOD) == []


@pytest.mark.parametrize(
    ("markdown", "target"),
    [
        ("See [the CLI](docs/cli.md).", "docs/cli.md"),
        ("![shot](docs/screenshots/a.png)", "docs/screenshots/a.png"),
        ('![shot](<docs/a b.png> "title")', "docs/a%20b.png"),
        ("[![badge](https://example.com/b.svg)](LICENSE)", "LICENSE"),
        ('<img src="docs/showcase.gif">', "docs/showcase.gif"),
        ('<a href="../CONTRIBUTING.md">x</a>', "../CONTRIBUTING.md"),
        ("[other]: docs/ref.md", "docs/ref.md"),
        ("[root](/docs/x.md)", "/docs/x.md"),
        ("[host](//example.com/x)", "//example.com/x"),
        ("[ftp](ftp://example.com/x)", "ftp://example.com/x"),
        ('<a href="javascript:alert(1)">x</a>', "javascript:alert(1)"),
        ("[no host](https:docs/x.md)", "https:docs/x.md"),
        ("[empty]()", ""),
    ],
)
def test_a_relative_link_or_image_is_found(links, markdown, target) -> None:
    assert links.bad_targets(GOOD + markdown + "\n") == [(GOOD.count("\n") + 1, target)]


@pytest.mark.parametrize(
    "target",
    [
        "http://example.com",
        "HTTPS://EXAMPLE.COM/x",
        "Http://example.com",
        "mailto:someone@example.com",
        "MAILTO:someone@example.com",
        "#setup",
    ],
)
def test_an_absolute_url_or_an_anchor_passes(links, target) -> None:
    assert links.bad_targets(f"[x]({target})\n") == []


def test_ascii_whitespace_around_an_html_target_is_ignored(links) -> None:
    html = '<a href=" https://example.com/x\t">x</a> <img src="\n#top ">\n'
    assert links.bad_targets(html) == []
    assert links.bad_targets('<img src=" docs/a.png ">\n') == [(1, " docs/a.png ")]


# Markdown that holds no link, although a reader that goes line by line would find one.
@pytest.mark.parametrize(
    "markdown",
    [
        "Text.\n\n    [x](docs/x.md)\n",
        "```\n``` not a closing fence\n[x](docs/x.md)\n```\n",
        "A span `over\n[x](docs/x.md)` two lines.\n",
        "[a]`code`(docs/x.md)\n",
        "\\[a](docs/x.md)\n",
    ],
    ids=[
        "indented_code_block",
        "closing_fence_with_text",
        "code_span_over_two_lines",
        "removed_span_joins_brackets",
        "escaped_bracket",
    ],
)
def test_text_that_is_not_a_link_passes(links, markdown) -> None:
    assert links.bad_targets(markdown) == []


def test_a_backtick_in_the_info_string_does_not_open_a_fence(links) -> None:
    assert links.bad_targets("``` a`b\n[x](docs/x.md)\n") == [(1, "docs/x.md")]


def test_a_reference_target_on_the_next_line_is_found(links) -> None:
    """Both the link that uses it and the definition are named."""
    assert links.bad_targets("[x]:\n  docs/ref.md\n") == [(1, "docs/ref.md")]
    assert links.bad_targets("See [x].\n\n[x]:\n  docs/ref.md\n") == [
        (1, "docs/ref.md"),
        (3, "docs/ref.md"),
    ]


def _metadata(description: str, kind: str = "text/markdown") -> bytes:
    head = "Metadata-Version: 2.4\nName: demo\nVersion: 1.2.3\n"
    return (head + f"Description-Content-Type: {kind}\n\n" + description).encode()


def _wheel(path: Path, description: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("demo-1.2.3.dist-info/METADATA", _metadata(description))
    return path


def _sdist(path: Path, description: str) -> Path:
    data = _metadata(description)
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo-1.2.3/PKG-INFO")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.parametrize("make", [_wheel, _sdist], ids=["wheel", "sdist"])
def test_the_long_description_inside_a_package_is_checked(links, tmp_path, capsys, make) -> None:
    name = "demo-1.2.3-py3-none-any.whl" if make is _wheel else "demo-1.2.3.tar.gz"
    (tmp_path / "good").mkdir()
    good = make(tmp_path / "good" / name, GOOD)
    bad = make(tmp_path / name, GOOD + "![shot](docs/a.png)\n")
    assert links.main([str(good)]) == 0
    assert links.main([str(bad)]) == 1
    out = capsys.readouterr().out
    assert f"{bad}:{GOOD.count(chr(10)) + 1}: 'docs/a.png' is not an anchor" in out


def test_non_ascii_text_in_a_package_is_read_as_utf_8(links, tmp_path) -> None:
    text = "# Café ✓\n\nÜber [the docs](https://example.com/é) ünd ![x](docs/é.png)\n"
    wheel = _wheel(tmp_path / "demo-1.2.3-py3-none-any.whl", text)
    assert links.long_description(wheel) == text
    assert links.problems([wheel]) == [
        f"{wheel}:3: 'docs/%C3%A9.png' is not an anchor or an https, http or mailto URL"
    ]


def test_metadata_that_is_not_utf_8_fails_clearly(links, tmp_path) -> None:
    wheel = tmp_path / "demo-1.2.3-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("demo-1.2.3.dist-info/METADATA", _metadata("Caf") + b"\xe9\n")
    [problem] = links.problems([wheel])
    assert problem.startswith(f"{wheel}: the metadata is not UTF-8")


@pytest.mark.parametrize(
    ("kind", "passed"),
    [("Text/Markdown; charset=UTF-8", True), ("text/x-rst", False), ("", False)],
)
def test_the_description_must_be_markdown(links, tmp_path, kind, passed) -> None:
    wheel = tmp_path / "demo-1.2.3-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("demo-1.2.3.dist-info/METADATA", _metadata(GOOD, kind))
    assert (links.problems([wheel]) == []) is passed


def test_a_package_without_a_long_description_fails(links, tmp_path) -> None:
    wheel = _wheel(tmp_path / "demo-1.2.3-py3-none-any.whl", "")
    assert links.problems([wheel]) == [f"{wheel}: the metadata has no long description"]


def test_a_file_that_is_not_a_package_fails(links, tmp_path) -> None:
    other = tmp_path / "SHA256SUMS"
    other.write_text("x", encoding="utf-8")
    assert links.main([str(other)]) == 1
    broken = tmp_path / "demo.whl"
    broken.write_text("not a zip", encoding="utf-8")
    assert links.problems([broken]) != []


def test_the_readme_has_only_links_that_work_on_pypi() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), str(ROOT / "README.md")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
