"""scripts/check_version_sync.py: the files that repeat the version agree with pyproject.toml."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_version_sync.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="scripts/ is not in the sdist")


@pytest.fixture
def sync():
    spec = importlib.util.spec_from_file_location("check_version_sync", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _repo(
    tmp_path: Path, pyproject: str = "1.2.3", known: str | None = "1.2.3", lock: str = "1.2.3"
) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "cja-audit-log-monitor"\nversion = "{pyproject}"\n', encoding="utf-8"
    )
    data = {"spec": "adobe-credentials/v1", "tool": "cja-audit-log-monitor"}
    if known is not None:
        data["tool_version"] = known
    (tmp_path / "known-differences.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "uv.lock").write_text(
        "version = 1\n\n"
        '[[package]]\nname = "click"\nversion = "8.1.0"\n\n'
        f'[[package]]\nname = "cja-audit-log-monitor"\nversion = "{lock}"\n'
        'source = { editable = "." }\n',
        encoding="utf-8",
    )
    return tmp_path


def test_files_that_agree_pass(sync, tmp_path, capsys) -> None:
    assert sync.main(["--root", str(_repo(tmp_path))]) == 0
    assert "agree: 1.2.3" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("versions", "named"),
    [
        ({"known": "1.2.2"}, "known-differences.json (tool_version) states '1.2.2'"),
        ({"known": None}, "known-differences.json (tool_version) states None"),
        ({"lock": "1.2.2"}, "uv.lock (package cja-audit-log-monitor) states '1.2.2'"),
        ({"pyproject": "1.3.0"}, "but pyproject.toml states '1.3.0'"),
    ],
)
def test_a_file_that_differs_is_named_with_both_values(
    sync, tmp_path, capsys, versions, named
) -> None:
    assert sync.main(["--root", str(_repo(tmp_path, **versions))]) == 1
    out = capsys.readouterr().out
    assert "do not agree" in out
    assert named in out
    assert "pyproject.toml states" in out


def test_a_lock_without_the_package_fails(sync, tmp_path) -> None:
    root = _repo(tmp_path)
    (root / "uv.lock").write_text('version = 1\n[[package]]\nname = "click"\n', encoding="utf-8")
    assert sync.problems(root) == [
        "uv.lock (package cja-audit-log-monitor) states None, but pyproject.toml states '1.2.3'"
    ]


def test_a_missing_or_broken_file_fails_with_a_message(sync, tmp_path, capsys) -> None:
    root = _repo(tmp_path)
    (root / "known-differences.json").write_text("{not json", encoding="utf-8")
    assert sync.main(["--root", str(root)]) == 1
    assert "could not be read" in capsys.readouterr().out
    (root / "known-differences.json").unlink()
    assert sync.main(["--root", str(root)]) == 1


def test_the_repository_files_agree() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout
