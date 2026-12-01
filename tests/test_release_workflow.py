"""The release model: a signed v<version> tag publishes, and the workflow holds the gates.

No person approves anything after the tag push. These tests read release.yml and the
release docs, so a gate that is taken out of the path to the upload fails here.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
DEVELOPMENT = ROOT / "docs" / "development.md"

# Each gate before the upload: the job that holds it, and a text that its step runs.
GATES = {
    "the tag is v plus the version": ("build", 'if [ "v$version" != "$GITHUB_REF_NAME" ]'),
    "the tagged commit is on main": ("build", 'git merge-base --is-ancestor "$GITHUB_SHA"'),
    "the changelog has a section": ("build", "CHANGELOG.md"),
    "CI ran and was not skipped": ("build", "The repository is private"),
    "the package builds once": ("build", "uv build"),
    "the installed wheel works": ("build", "--help"),
}
# Each check after the upload, in the verify job.
AFTER_UPLOAD = [
    "https://pypi.org/pypi/$project/$version/json",
    "diff built.txt pypi.txt",
    "gh release download",
    "sha256sum -c SHA256SUMS",
    "diff expected.txt assets.txt",
    "/provenance",
]


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML reads the key "on" as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _all_needs(jobs: dict[str, Any], name: str) -> set[str]:
    """Every job that ``name`` waits for, directly or through another job."""
    found: set[str] = set()
    todo = _needs(jobs[name])
    while todo:
        job = todo.pop()
        if job not in found:
            found.add(job)
            todo += _needs(jobs[job])
    return found


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


@pytest.fixture(scope="module")
def release() -> dict[str, Any]:
    return _load(RELEASE)


def test_only_a_version_tag_starts_the_release(release) -> None:
    assert release["on"] == {"push": {"tags": ["v*.*.*"]}}


def test_the_upload_job_uses_the_pypi_environment_and_trusted_publishing(release) -> None:
    publish = release["jobs"]["publish"]
    assert publish["environment"] == "pypi"
    assert publish["permissions"] == {"id-token": "write"}
    uses = [step.get("uses", "") for step in publish["steps"]]
    assert any(use.startswith("pypa/gh-action-pypi-publish@") for use in uses)


def test_the_upload_job_waits_for_every_gate(release) -> None:
    jobs = release["jobs"]
    assert set(_needs(jobs["publish"])) == {"ci", "build"}
    assert "ci" in _all_needs(jobs, "build")
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yml"


def test_no_job_on_the_path_to_the_upload_runs_after_a_failure(release) -> None:
    """With no ``if``, a job runs only when every job it needs passed, not when skipped."""
    jobs = release["jobs"]
    for name in {"publish", *_all_needs(jobs, "publish")}:
        assert "if" not in jobs[name], name


@pytest.mark.parametrize("gate", GATES)
def test_each_gate_is_in_a_job_that_the_upload_waits_for(release, gate: str) -> None:
    job, text = GATES[gate]
    assert job in _all_needs(release["jobs"], "publish")
    assert text in _runs(release["jobs"][job])


def test_the_built_files_are_the_uploaded_files(release) -> None:
    jobs = release["jobs"]
    steps = jobs["build"]["steps"]
    uploaded = [step for step in steps if "upload-artifact" in step.get("uses", "")]
    assert [step["with"]["name"] for step in uploaded] == ["dist"]
    for name in ("publish", "github-release", "verify"):
        downloads = [s for s in jobs[name]["steps"] if "download-artifact" in s.get("uses", "")]
        assert [step["with"]["name"] for step in downloads] == ["dist"], name
        assert "uv build" not in _runs(jobs[name]), name


def test_the_github_release_comes_after_the_upload_and_has_checksums(release) -> None:
    job = release["jobs"]["github-release"]
    assert _needs(job) == ["publish"]
    assert "> SHA256SUMS" in _runs(job)
    assert 'gh release create "$GITHUB_REF_NAME" dist/*' in _runs(job)


def test_the_checks_after_the_upload_run_last(release) -> None:
    job = release["jobs"]["verify"]
    assert _needs(job) == ["github-release"]
    for text in AFTER_UPLOAD:
        assert text in _runs(job), text


def test_no_job_waits_for_a_person(release) -> None:
    assert "workflow_dispatch" not in release["on"]
    for name, job in release["jobs"].items():
        assert job.get("environment") in (None, "pypi"), name
        assert "pypi" != job.get("environment") or name == "publish", name


def test_every_action_is_pinned_to_a_commit() -> None:
    for path in (RELEASE, CI):
        for use in re.findall(r"uses: (\S+)", path.read_text(encoding="utf-8")):
            if use.startswith("./"):
                continue
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", use), use


def test_the_release_docs_say_that_the_tag_publishes() -> None:
    text = DEVELOPMENT.read_text(encoding="utf-8")
    section = text[text.index("## Releases") : text.index("## Project layout")]
    assert not re.search(r"\bapprove\b|\bwaits\b", section, re.I)
    assert "no further approval" in section
    assert "git tag -s v" in section
