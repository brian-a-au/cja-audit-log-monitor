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
        ('![shot](<docs/a b.png> "title")', "docs/a b.png"),
        ("[![badge](https://example.com/b.svg)](LICENSE)", "LICENSE"),
        ('<img src="docs/showcase.gif">', "docs/showcase.gif"),
        ('<a href="../CONTRIBUTING.md">x</a>', "../CONTRIBUTING.md"),
        ("[ref]: docs/ref.md", "docs/ref.md"),
        ("[plain](http://example.com)", "http://example.com"),
        ("[root](/docs/x.md)", "/docs/x.md"),
        ("[empty]()", ""),
    ],
)
def test_a_relative_link_or_image_is_found(links, markdown, target) -> None:
    assert links.bad_targets(GOOD + markdown + "\n") == [(GOOD.count("\n") + 1, target)]


def _metadata(description: str) -> bytes:
    head = "Metadata-Version: 2.4\nName: demo\nVersion: 1.2.3\n"
    return (head + "Description-Content-Type: text/markdown\n\n" + description).encode()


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
    assert f"{bad}:{GOOD.count(chr(10)) + 1}: 'docs/a.png' is not an https:// URL" in out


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
