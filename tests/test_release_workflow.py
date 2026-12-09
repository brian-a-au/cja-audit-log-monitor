"""The release model: a signed v<version> tag publishes, and the workflow holds the gates.

No person approves anything after the tag push. These tests read the parsed release.yml
and the release docs, so a gate that is taken out of the path to the upload fails here.
A gate also fails when its step is gone, its command is only in a comment, or it has an
``if`` or ``continue-on-error`` that lets the upload go on without it.
"""

import copy
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
CI_SCRIPT = ROOT / "scripts" / "ci.sh"
DEVELOPMENT = ROOT / "docs" / "development.md"

# Each gate before the upload: the job and the step that hold it, and a command that the
# step runs on a line that is not a comment.
GATES = {
    "CI ran and was not skipped": ("build", "Check that CI ran", "exit 1"),
    "the tag is v plus the version": (
        "build",
        "Check tag matches package version",
        'if [ "v$version" != "$GITHUB_REF_NAME" ]; then',
    ),
    "the tag is signed and annotated": (
        "build",
        "Check the release tag is signed and annotated",
        'if [ "$(jq -r .verification.verified answer.json)" != "true" ]; then',
    ),
    "the tagged commit is on main": (
        "build",
        "Check the tagged commit is on main",
        'if ! git merge-base --is-ancestor "$GITHUB_SHA" origin/main; then',
    ),
    "the changelog has a section": (
        "build",
        "Check the changelog has a section for the version",
        'if ! cut -c "1-${#heading}" CHANGELOG.md | grep -qxF -- "$heading"; then',
    ),
    "the version files agree": (
        "build",
        "Check the version files agree",
        "uv run --no-project python scripts/check_version_sync.py",
    ),
    "the package builds once": (
        "build",
        "Build",
        "uv build --no-build-isolation --out-dir dist/packages",
    ),
    "the installed wheel works": (
        "check-dist",
        "Smoke test the installed wheel",
        '"$RUNNER_TEMP/smoke/bin/cja-audit-log-monitor" --help',
    ),
    "the README links work on PyPI": (
        "check-dist",
        "Check the README links in the built packages",
        "uv run --locked --only-group readme python"
        " scripts/check_pypi_readme_links.py dist/packages/*.whl dist/packages/*.tar.gz",
    ),
}
# Each gate may pin more commands than the one in GATES. All must be on lines that are not
# comments.
MORE_GATE_COMMANDS = {
    "the tag is v plus the version": [
        "version=$(uv run --no-project python -c "
        "\"import tomllib;print(tomllib.load(open('pyproject.toml','rb'))"
        "['project']['version'])\")",
    ],
    "the tagged commit is on main": [
        'if [ "$fetched" != true ]; then',
    ],
    "the changelog has a section": [
        'heading="## [$VERSION] - "',
    ],
    "the installed wheel works": [
        'uv venv "$RUNNER_TEMP/smoke"',
        'uv pip install --python "$RUNNER_TEMP/smoke" dist/packages/*.whl',
        'version="${GITHUB_REF_NAME#v}"',
        'shown=$("$RUNNER_TEMP/smoke/bin/cja-audit-log-monitor" --version)',
        'if [ "$shown" != "cja-audit-log-monitor, version $version" ]; then',
    ],
}
# The only gate with an ``if``: it runs, and fails, when the CI jobs were skipped.
ALLOWED_IF = {"Check that CI ran": "github.event.repository.private"}
# The signed tag gate checks each of these on a line that is not a comment.
SIGNED_TAG_CHECKS = [
    'if [ "$type" != "tag" ]; then',
    'if [ "$(jq -r .tag answer.json)" != "$GITHUB_REF_NAME" ]; then',
    'if [ "$(jq -r .object.sha answer.json)" != "$GITHUB_SHA" ]; then',
    'if [ "$(jq -r .verification.verified answer.json)" != "true" ]; then',
]
# Each check after the upload, in the verify job. Each must be part of a line that is not
# a comment.
AFTER_UPLOAD = [
    "(cd dist/packages && sha256sum --strict -c ../SHA256SUMS)",
    "sort dist/SHA256SUMS > built.txt",
    "https://pypi.org/pypi/$project/$version/json",
    "comm -13 built.txt pypi.txt",
    "diff built.txt pypi.txt",
    "gh release download",
    "sha256sum -c SHA256SUMS",
    "diff expected.txt assets.txt",
    "sort published/SHA256SUMS | diff built.txt -",
    "cmp dist/SHA256SUMS published/SHA256SUMS",
    "/provenance",
    "['attestation_bundles']",
]
# The GitHub release: the check of the files and the release with the build's SHA256SUMS.
GITHUB_RELEASE = [
    'gh release create "$GITHUB_REF_NAME" dist/packages/* dist/SHA256SUMS',
]
# The build job builds into dist/packages, the folder that the PyPI upload reads, removes
# the .gitignore that uv build writes there, and writes SHA256SUMS right after into dist/.
# The artifact is the one folder dist/. The upload job checks the downloaded packages
# against SHA256SUMS before the upload.
REMOVE_GITIGNORE = "Remove the .gitignore that uv build writes"
REMOVE_GITIGNORE_COMMAND = "rm -f dist/packages/.gitignore"
WRITE_SUMS = "Write SHA256SUMS"
WRITE_SUMS_COMMAND = "cd dist/packages && sha256sum -- *.whl *.tar.gz > ../SHA256SUMS"
CHECK_SUMS = "Check the files to upload against SHA256SUMS"
SUMS_HASH_LINES = [
    "sums_hash=$(sha256sum dist/SHA256SUMS | cut -d ' ' -f 1)",
    'echo "sums_sha256=$sums_hash" >> "$GITHUB_OUTPUT"',
]
CHECK_DIST_SUMS = "Check the files against SHA256SUMS"
VERIFY_SUMS = "Check the built files against SHA256SUMS"
CHECK_SUMS_COMMANDS = [
    'if [ -z "$SUMS_SHA256" ]; then',
    'if [ "$(sha256sum dist/SHA256SUMS | cut -d \' \' -f 1)" != "$SUMS_SHA256" ]; then',
    "(cd dist/packages && sha256sum --strict -c ../SHA256SUMS)",
    "cut -d' ' -f3 dist/SHA256SUMS | sort > listed.txt",
    "find dist/packages -mindepth 1 -maxdepth 1 -printf '%f\\n' | sort > present.txt",
    "diff listed.txt present.txt",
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


def _commands(step: dict[str, Any]) -> list[str]:
    """The lines of a step's script that are not comments."""
    lines = [line.strip() for line in str(step.get("run", "")).splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def gate_problems(workflow: dict[str, Any]) -> list[str]:
    """Each way in which a gate does not stop the upload. Empty when every gate holds."""
    jobs = workflow["jobs"]
    problems = []
    before_upload = _all_needs(jobs, "publish")
    for gate, (job_name, step_name, command) in GATES.items():
        job = jobs.get(job_name, {})
        if job_name not in before_upload:
            problems.append(f"{gate}: the upload does not wait for {job_name}")
        if "continue-on-error" in job:
            problems.append(f"{gate}: {job_name} has continue-on-error")
        steps = [step for step in job.get("steps", []) if step.get("name") == step_name]
        if len(steps) != 1:
            problems.append(f"{gate}: no single step named {step_name!r}")
            continue
        step = steps[0]
        if "continue-on-error" in step:
            problems.append(f"{gate}: the step has continue-on-error")
        if step.get("if") != ALLOWED_IF.get(step_name):
            problems.append(f"{gate}: the step has the condition {step.get('if')!r}")
        for wanted in [command, *MORE_GATE_COMMANDS.get(gate, [])]:
            if wanted not in _commands(step):
                problems.append(f"{gate}: the step does not run {wanted!r}")
    return problems


def after_upload_problems(workflow: dict[str, Any], job_name: str, checks: list[str]) -> list[str]:
    """Each way in which a job after the upload does not run its checks. Empty when all run.

    No step and not the job may have an ``if`` or ``continue-on-error``, and each check must
    be part of a line that is not a comment.
    """
    job = workflow["jobs"].get(job_name, {})
    problems = []
    for key in ("if", "continue-on-error"):
        if key in job:
            problems.append(f"{job_name}: the job has {key}")
    steps = job.get("steps", [])
    for step in steps:
        for key in ("if", "continue-on-error"):
            if key in step:
                problems.append(f"{job_name}: the step {step.get('name')!r} has {key}")
    commands = [line for step in steps for line in _commands(step)]
    for check in checks:
        if not any(check in line for line in commands):
            problems.append(f"{job_name}: no step runs {check!r}")
    return problems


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
    assert set(_needs(jobs["publish"])) == {"ci", "build", "check-dist"}
    assert "build" in _needs(jobs["check-dist"])
    assert "ci" in _all_needs(jobs, "build")
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yml"


def test_no_job_on_the_path_to_the_upload_runs_after_a_failure(release) -> None:
    """With no ``if``, a job runs only when every job it needs passed, not when skipped."""
    jobs = release["jobs"]
    for name in {"publish", *_all_needs(jobs, "publish")}:
        assert "if" not in jobs[name], name


def test_every_gate_stops_the_upload(release) -> None:
    assert gate_problems(release) == []


def test_the_signed_tag_gate_checks_the_ref_the_target_the_name_and_the_signature(
    release,
) -> None:
    steps = release["jobs"]["build"]["steps"]
    step = next(
        s for s in steps if s.get("name") == "Check the release tag is signed and annotated"
    )
    commands = _commands(step)
    for check in SIGNED_TAG_CHECKS:
        assert check in commands, check
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    names = [s.get("name") for s in steps]
    assert names.index("Check the release tag is signed and annotated") < names.index("Build")


def _signed_tag_step(workflow: dict[str, Any]) -> dict[str, Any]:
    steps = workflow["jobs"]["build"]["steps"]
    return next(
        s for s in steps if s.get("name") == "Check the release tag is signed and annotated"
    )


def _comment_out(workflow: dict[str, Any]) -> None:
    step = _signed_tag_step(workflow)
    step["run"] = "\n".join(f"# {line}" for line in step["run"].splitlines())


def _never_run(workflow: dict[str, Any]) -> None:
    _signed_tag_step(workflow)["if"] = False


def _go_on_after_failure(workflow: dict[str, Any]) -> None:
    _signed_tag_step(workflow)["continue-on-error"] = True


def _job_goes_on_after_failure(workflow: dict[str, Any]) -> None:
    workflow["jobs"]["build"]["continue-on-error"] = True


def _remove_step(workflow: dict[str, Any]) -> None:
    steps = workflow["jobs"]["build"]["steps"]
    steps.remove(_signed_tag_step(workflow))


def _build_step(workflow: dict[str, Any], gate: str) -> dict[str, Any]:
    job, name = GATES[gate][:2]
    return next(s for s in workflow["jobs"][job]["steps"] if s.get("name") == name)


NEW_GATES = ["the version files agree", "the README links work on PyPI"]


@pytest.mark.parametrize("gate", NEW_GATES)
@pytest.mark.parametrize(
    "change",
    [
        lambda w, g: _build_step(w, g).update(
            run="\n".join(f"# {line}" for line in _build_step(w, g)["run"].splitlines())
        ),
        lambda w, g: _build_step(w, g).update({"if": False}),
        lambda w, g: _build_step(w, g).update({"continue-on-error": True}),
        lambda w, g: w["jobs"][GATES[g][0]]["steps"].remove(_build_step(w, g)),
    ],
    ids=["comment_out", "step_if", "step_continue", "remove_step"],
)
def test_a_version_or_readme_gate_that_no_longer_stops_the_upload_is_found(
    release, gate, change
) -> None:
    assert gate_problems(release) == []
    workflow = copy.deepcopy(release)
    change(workflow, gate)
    assert any(problem.startswith(gate) for problem in gate_problems(workflow))


def test_the_version_gate_runs_before_the_build_and_the_readme_gate_on_the_built_files(
    release,
) -> None:
    names = [s.get("name") for s in release["jobs"]["build"]["steps"]]
    assert names.index(GATES["the version files agree"][1]) < names.index("Build")
    steps = release["jobs"]["check-dist"]["steps"]
    names = [s.get("name") for s in steps]
    download = next(i for i, s in enumerate(steps) if "download-artifact" in s.get("uses", ""))
    assert download < names.index(GATES["the README links work on PyPI"][1])


def test_pull_requests_run_the_version_and_readme_gates() -> None:
    """ci.yml and scripts/ci.sh run both scripts, so a pull request finds a mismatch."""
    build = _load(CI)["jobs"]["build"]
    names = [s.get("name") for s in build["steps"]]
    version = names.index("Check the version files agree")
    readme = names.index("Check the README links in the built packages")
    assert version < names.index("Build sdist and wheel") < readme
    for index in (version, readme):
        assert not {"if", "continue-on-error"} & set(build["steps"][index])
    commands = _commands(build["steps"][version]) + _commands(build["steps"][readme])
    assert "uv run --no-project python scripts/check_version_sync.py" in commands
    assert (
        "uv run --locked python scripts/check_pypi_readme_links.py"
        " dist/*.whl dist/*.tar.gz" in commands
    )
    script = CI_SCRIPT.read_text(encoding="utf-8")
    body = script[script.index("build() {") : script.index("\n}\n", script.index("build() {"))]
    lines = [line.strip() for line in body.splitlines()]
    assert "uv run --no-project python scripts/check_version_sync.py" in lines
    assert "UV_PROJECT_ENVIRONMENT=.ci/venv-build uv run --quiet --locked \\" in lines
    assert "python scripts/check_pypi_readme_links.py .ci/dist/*.whl .ci/dist/*.tar.gz" in lines


def _upload_skips_build(workflow: dict[str, Any]) -> None:
    workflow["jobs"]["publish"]["needs"] = ["ci"]


@pytest.mark.parametrize(
    "change",
    [
        _comment_out,
        _never_run,
        _go_on_after_failure,
        _job_goes_on_after_failure,
        _remove_step,
        _upload_skips_build,
    ],
)
def test_a_signed_tag_gate_that_no_longer_stops_the_upload_is_found(release, change) -> None:
    workflow = copy.deepcopy(release)
    change(workflow)
    assert any(problem.startswith("the tag is signed") for problem in gate_problems(workflow))


def test_the_built_files_are_the_uploaded_files(release) -> None:
    jobs = release["jobs"]
    steps = jobs["build"]["steps"]
    uploaded = [step for step in steps if "upload-artifact" in step.get("uses", "")]
    assert [step["with"]["name"] for step in uploaded] == ["dist"]
    for name in ("check-dist", "publish", "github-release", "verify"):
        downloads = [s for s in jobs[name]["steps"] if "download-artifact" in s.get("uses", "")]
        assert [step["with"]["name"] for step in downloads] == ["dist"], name
        assert "uv build" not in _runs(jobs[name]), name


def test_the_github_release_comes_after_the_upload_and_has_checksums(release) -> None:
    assert set(_needs(release["jobs"]["github-release"])) == {"build", "publish"}
    for key in ("if", "continue-on-error"):
        assert key not in _named_step(release, "github-release", CHECK_SUMS), key
    github_release = release["jobs"]["github-release"]["steps"]
    names = [s.get("name") for s in github_release]
    download = next(
        i for i, s in enumerate(github_release) if "download-artifact" in s.get("uses", "")
    )
    assert download < names.index(CHECK_SUMS)
    assert names.index(CHECK_SUMS) + 1 == names.index("Create GitHub release")
    assert _named_step(release, "github-release", CHECK_SUMS)["env"] == {
        "SUMS_SHA256": "${{ needs.build.outputs.sums_sha256 }}"
    }
    for command in CHECK_SUMS_COMMANDS:
        assert command in _commands(_named_step(release, "github-release", CHECK_SUMS))
    assert after_upload_problems(release, "github-release", GITHUB_RELEASE) == []


def test_the_checks_after_the_upload_run_last(release) -> None:
    assert _needs(release["jobs"]["verify"]) == ["build", "github-release"]
    assert after_upload_problems(release, "verify", AFTER_UPLOAD) == []


def _named_step(workflow: dict[str, Any], job_name: str, step_name: str) -> dict[str, Any]:
    return next(s for s in workflow["jobs"][job_name]["steps"] if s.get("name") == step_name)


def _last_run_step(workflow: dict[str, Any], job_name: str) -> dict[str, Any]:
    return [s for s in workflow["jobs"][job_name]["steps"] if "run" in s][-1]


@pytest.mark.parametrize("job_name", ["github-release", "verify"])
@pytest.mark.parametrize(
    "change",
    [
        lambda step, job: step.update(
            run="\n".join(f"# {line}" for line in step["run"].splitlines())
        ),
        lambda step, job: step.update({"if": False}),
        lambda step, job: step.update({"continue-on-error": True}),
        lambda step, job: job.update({"if": False}),
        lambda step, job: job.update({"continue-on-error": True}),
    ],
    ids=["comment_out", "step_if", "step_continue", "job_if", "job_continue"],
)
def test_a_check_after_the_upload_that_no_longer_runs_is_found(release, job_name, change) -> None:
    checks = {"github-release": GITHUB_RELEASE, "verify": AFTER_UPLOAD}[job_name]
    workflow = copy.deepcopy(release)
    change(_last_run_step(workflow, job_name), workflow["jobs"][job_name])
    assert after_upload_problems(workflow, job_name, checks) != []


def _step_index(steps: list[dict[str, Any]], match) -> int | None:
    found = [i for i, step in enumerate(steps) if match(step)]
    return found[0] if len(found) == 1 else None


def checksum_problems(workflow: dict[str, Any], job_name: str = "publish") -> list[str]:
    """Each way in which the upload can take files that are not the built ones.

    Empty when the build job builds into dist/packages, removes the .gitignore of uv build,
    writes SHA256SUMS right after into dist/ and keeps the one folder dist/ as the artifact,
    and the upload job checks the packages against it before it uploads dist/packages.
    """
    jobs = workflow["jobs"]
    problems = []
    build = jobs.get("build", {}).get("steps", [])
    built = _step_index(build, lambda s: s.get("name") == "Build")
    remove = _step_index(build, lambda s: s.get("name") == REMOVE_GITIGNORE)
    write = _step_index(build, lambda s: s.get("name") == WRITE_SUMS)
    upload = _step_index(build, lambda s: "upload-artifact" in s.get("uses", ""))
    if None in (built, remove, write, upload):
        problems.append("build: no single Build, .gitignore, SHA256SUMS and upload-artifact step")
    else:
        if not built + 1 == remove == write - 1:
            problems.append("build: the .gitignore and SHA256SUMS steps do not follow the build")
        if not write < upload:
            problems.append("build: SHA256SUMS is written after the artifact upload")
        for index, name, command in (
            (remove, REMOVE_GITIGNORE, REMOVE_GITIGNORE_COMMAND),
            (write, WRITE_SUMS, WRITE_SUMS_COMMAND),
        ):
            for key in ("if", "continue-on-error"):
                if key in build[index]:
                    problems.append(f"build: the step {name!r} has {key}")
            if command not in _commands(build[index]):
                problems.append(f"build: the step does not run {command!r}")
        if build[write].get("id") != "sums" or not set(SUMS_HASH_LINES) <= set(
            _commands(build[write])
        ):
            problems.append("build: the SHA256SUMS step does not write the output sums_sha256")
        outputs = jobs["build"].get("outputs", {})
        if outputs != {"sums_sha256": "${{ steps.sums.outputs.sums_sha256 }}"}:
            problems.append(f"build: the outputs are {outputs!r}")
        path = build[upload].get("with", {}).get("path")
        if path != "dist/":
            problems.append(f"build: the artifact path is {path!r}, not the one folder dist/")
    for name, job in jobs.items():
        if name != "build" and any(
            "upload-artifact" in s.get("uses", "") for s in job.get("steps", [])
        ):
            problems.append(f"{name}: the job uploads an artifact")
    problems += _upload_job_problems(jobs, job_name)
    return problems


def _upload_job_problems(jobs: dict[str, Any], job_name: str) -> list[str]:
    """The check of a job that uploads: after the download, right before the upload."""
    problems = []
    job = jobs.get(job_name, {})
    for key in ("if", "continue-on-error"):
        if key in job:
            problems.append(f"{job_name}: the job has {key}")
    steps = job.get("steps", [])
    download = _step_index(steps, lambda s: "download-artifact" in s.get("uses", ""))
    check = _step_index(steps, lambda s: s.get("name") == CHECK_SUMS)
    if job_name == "publish":
        upload = _step_index(steps, lambda s: "gh-action-pypi-publish" in s.get("uses", ""))
    else:
        upload = _step_index(steps, lambda s: s.get("name") == "Create GitHub release")
    if download is None or check is None or upload is None:
        problems.append(f"{job_name}: no single download, check and upload step")
        return problems
    if not download + 1 == check == upload - 1:
        problems.append(f"{job_name}: the download, the check and the upload are not in a row")
    for index in (download, upload):
        for key in ("if", "continue-on-error"):
            if key in steps[index]:
                problems.append(f"{job_name}: the download or upload step has {key}")
    if steps[download].get("with", {}).get("path") != "dist/":
        problems.append(f"{job_name}: the artifact is not downloaded to dist/")
    if job_name == "publish" and steps[upload].get("with", {}).get("packages-dir") != (
        "dist/packages/"
    ):
        problems.append("publish: the upload does not read dist/packages/")
    for key in ("if", "continue-on-error"):
        if key in steps[check]:
            problems.append(f"{job_name}: the step {CHECK_SUMS!r} has {key}")
    if steps[check].get("env") != {"SUMS_SHA256": "${{ needs.build.outputs.sums_sha256 }}"}:
        problems.append(f"{job_name}: the check does not get the hash of SHA256SUMS from build")
    for command in CHECK_SUMS_COMMANDS:
        if command not in _commands(steps[check]):
            problems.append(f"{job_name}: the check does not run {command!r}")
    return problems


def test_the_upload_checks_the_files_against_the_sums_of_the_build(release) -> None:
    assert checksum_problems(release) == []


def _job_step(workflow: dict[str, Any], job_name: str, name: str) -> dict[str, Any]:
    return _named_step(workflow, job_name, name)


def _move_check_after_upload(workflow: dict[str, Any], job_name: str) -> None:
    steps = workflow["jobs"][job_name]["steps"]
    step = _job_step(workflow, job_name, CHECK_SUMS)
    steps.remove(step)
    steps.append(step)


def _insert_between_check_and_upload(workflow: dict[str, Any], job_name: str) -> None:
    steps = workflow["jobs"][job_name]["steps"]
    steps.insert(
        steps.index(_job_step(workflow, job_name, CHECK_SUMS)) + 1,
        {"name": "Change the files", "run": "touch dist/packages/x"},
    )


def _download_step(workflow: dict[str, Any], job_name: str) -> dict[str, Any]:
    return next(
        s for s in workflow["jobs"][job_name]["steps"] if "download-artifact" in s.get("uses", "")
    )


def _upload_step(workflow: dict[str, Any], job_name: str) -> dict[str, Any]:
    steps = workflow["jobs"][job_name]["steps"]
    return next(
        s
        for s in steps
        if "gh-action-pypi-publish" in s.get("uses", "") or s.get("name") == "Create GitHub release"
    )


def _insert_between_download_and_check(workflow: dict[str, Any], job_name: str) -> None:
    steps = workflow["jobs"][job_name]["steps"]
    steps.insert(
        steps.index(_download_step(workflow, job_name)) + 1,
        {"name": "Change the tools", "run": "echo /tmp/bin >> $GITHUB_PATH"},
    )


def _drop_line(workflow: dict[str, Any], job_name: str, start: str) -> None:
    """Remove the line that starts a block of the check, and the lines of that block."""
    step = _job_step(workflow, job_name, CHECK_SUMS)
    lines = step["run"].splitlines()
    index = next(i for i, line in enumerate(lines) if line.strip().startswith(start))
    step["run"] = "\n".join(lines[:index] + lines[index + 4 :]) + "\n"


def _no_hash_from_build(workflow: dict[str, Any], job_name: str) -> None:
    _job_step(workflow, job_name, CHECK_SUMS).pop("env")


def _add_upload_artifact(workflow: dict[str, Any], job_name: str) -> None:
    workflow["jobs"]["check-dist"]["steps"].append(
        {"uses": "actions/upload-artifact@" + "0" * 40, "with": {"name": "dist"}}
    )


MUTATIONS = {
    "remove_check": lambda w, j: w["jobs"][j]["steps"].remove(_job_step(w, j, CHECK_SUMS)),
    "comment_out_check": lambda w, j: _job_step(w, j, CHECK_SUMS).update(
        run="\n".join(f"# {line}" for line in _job_step(w, j, CHECK_SUMS)["run"].splitlines())
    ),
    "step_between_download_and_check": _insert_between_download_and_check,
    "upload_if": lambda w, j: _upload_step(w, j).update({"if": "always()"}),
    "upload_continue": lambda w, j: _upload_step(w, j).update({"continue-on-error": True}),
    "download_if": lambda w, j: _download_step(w, j).update({"if": False}),
    "download_continue": lambda w, j: _download_step(w, j).update({"continue-on-error": True}),
    "check_if": lambda w, j: _job_step(w, j, CHECK_SUMS).update({"if": False}),
    "check_continue": lambda w, j: _job_step(w, j, CHECK_SUMS).update({"continue-on-error": True}),
    "job_continue": lambda w, j: w["jobs"][j].update({"continue-on-error": True}),
    "check_after_upload": _move_check_after_upload,
    "step_between_check_and_upload": _insert_between_check_and_upload,
    "check_skips_hidden_files": lambda w, j: _job_step(w, j, CHECK_SUMS).update(
        run=_job_step(w, j, CHECK_SUMS)["run"].replace("-mindepth 1", "-mindepth 1 -name '[!.]*'")
    ),
    "empty_hash_is_not_refused": lambda w, j: _drop_line(w, j, 'if [ -z "$SUMS_SHA256" ]'),
    "wrong_hash_is_not_refused": lambda w, j: _drop_line(w, j, 'if [ "$(sha256sum dist/SHA256SUMS'),
    "hash_is_not_given": _no_hash_from_build,
}


@pytest.mark.parametrize("job_name", ["publish", "github-release"])
@pytest.mark.parametrize("name", list(MUTATIONS))
def test_a_check_that_no_longer_guards_an_upload_job_is_found(release, job_name, name) -> None:
    assert checksum_problems(release, job_name) == []
    workflow = copy.deepcopy(release)
    MUTATIONS[name](workflow, job_name)
    assert checksum_problems(workflow, job_name) != []


def test_a_job_other_than_build_that_uploads_an_artifact_is_found(release) -> None:
    workflow = copy.deepcopy(release)
    _add_upload_artifact(workflow, "check-dist")
    assert any("uploads an artifact" in p for p in checksum_problems(workflow))


@pytest.mark.parametrize(
    "change",
    [
        lambda w: _named_step(w, "build", WRITE_SUMS).update({"if": False}),
        lambda w: _named_step(w, "build", WRITE_SUMS).update({"continue-on-error": True}),
        lambda w: w["jobs"]["build"]["steps"].remove(_named_step(w, "build", WRITE_SUMS)),
        lambda w: _named_step(w, "build", WRITE_SUMS).update(
            run="cd dist/packages && sha256sum -- *.whl *.tar.gz > SHA256SUMS"
        ),
        lambda w: w["jobs"]["build"]["steps"].remove(_named_step(w, "build", REMOVE_GITIGNORE)),
        lambda w: _named_step(w, "build", REMOVE_GITIGNORE).update({"if": False}),
        lambda w: next(
            s for s in w["jobs"]["publish"]["steps"] if "pypi-publish" in s.get("uses", "")
        ).pop("with"),
        lambda w: next(
            s for s in w["jobs"]["build"]["steps"] if "upload-artifact" in s.get("uses", "")
        )["with"].update(path="dist/packages/\ndist/SHA256SUMS\n"),
    ],
    ids=[
        "write_if",
        "write_continue",
        "remove_write",
        "write_into_packages",
        "remove_gitignore_step",
        "gitignore_step_if",
        "upload_reads_dist",
        "artifact_of_two_paths",
    ],
)
def test_a_build_step_that_no_longer_guards_the_upload_is_found(release, change) -> None:
    workflow = copy.deepcopy(release)
    change(workflow)
    assert checksum_problems(workflow) != []


def test_only_the_build_writes_sha256sums_and_the_release_attaches_it(release) -> None:
    """github-release and verify use the SHA256SUMS of the build, not one of their own."""
    for name, job in release["jobs"].items():
        if name != "build":
            assert not re.search(r">\s*\S*SHA256SUMS", _runs(job)), name
    for name in ("github-release", "verify"):
        downloads = [
            s for s in release["jobs"][name]["steps"] if "download-artifact" in s.get("uses", "")
        ]
        assert [step["with"]["path"] for step in downloads] == ["dist/"], name


def _gnu_tools_or_skip(tmp_path: Path) -> None:
    """The steps use GNU find -printf and sha256sum --strict, as on the GitHub runner."""
    if shutil.which("bash") is None or shutil.which("sha256sum", path="/usr/bin:/bin") is None:
        pytest.skip("bash or sha256sum is not installed")
    find = subprocess.run(  # noqa: S603
        ["find", ".", "-maxdepth", "0", "-printf", ""],  # noqa: S607
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        check=False,
    )
    if find.returncode != 0:
        pytest.skip("find has no -printf here (GNU find runs on GitHub)")


@pytest.mark.parametrize(
    ("extra", "passed"),
    [(None, True), (".hidden", False), ("other.whl", False)],
    ids=["only_the_built_files", "a_hidden_file_was_added", "a_file_was_added"],
)
@pytest.mark.parametrize("job_name", ["publish", "github-release"])
def test_the_build_steps_and_the_upload_check_work_together(
    release, tmp_path, extra, passed, job_name
) -> None:
    """Run the build steps after the build, then the check of the upload job, in bash."""
    _gnu_tools_or_skip(tmp_path)
    packages = tmp_path / "dist" / "packages"
    packages.mkdir(parents=True)
    for name in (WHEEL, SDIST, ".gitignore"):
        (packages / name).write_text(name, encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(tmp_path / "out.txt")}
    for name in (REMOVE_GITIGNORE, WRITE_SUMS):
        result = _bash_step(tmp_path, _named_step(release, "build", name)["run"], env)
        assert result.returncode == 0, result.stderr
    assert not (packages / ".gitignore").exists()
    if extra:
        (packages / extra).write_text("not built", encoding="utf-8")
    step = _named_step(release, job_name, CHECK_SUMS)
    result = _bash_step(tmp_path, step["run"], _hash_env(tmp_path))
    assert (result.returncode == 0) is passed, result.stdout + result.stderr


WHEEL = "cja_audit_log_monitor-1.2.3-py3-none-any.whl"
SDIST = "cja_audit_log_monitor-1.2.3.tar.gz"
BUILT = {WHEEL: "a" * 64, SDIST: "b" * 64}


def _pypi_answer(files: dict[str, str]) -> str:
    urls = [{"filename": name, "digests": {"sha256": digest}} for name, digest in files.items()]
    return json.dumps({"urls": urls})


def _run_pypi_check(release, tmp_path: Path, answers: list[str | None]):
    """Run the PyPI step with a stand-in curl that gives the answers in turn.

    ``None`` is a failed request, as when PyPI does not know the version yet. The last
    answer repeats. Returns the result and the number of requests.
    """
    tools = tmp_path / "bin"
    tools.mkdir()
    replies = tmp_path / "replies"
    replies.mkdir()
    for i, answer in enumerate(answers, start=1):
        (replies / f"{i}.json").write_text(answer or "", encoding="utf-8")
    (replies / "last.json").write_text(answers[-1] or "", encoding="utf-8")
    curl = "\n".join(
        [
            'n=$(cat "$TRIES" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$TRIES"',
            'answer="$REPLIES/$n.json"; [ -f "$answer" ] || answer="$REPLIES/last.json"',
            '[ -s "$answer" ] || exit 22',
            'while [ "$1" != "-o" ]; do shift; done',
            'cp "$answer" "$2"',
        ]
    )
    for name, body in {
        "curl": curl,
        "sleep": "exit 0",
        "python3": f'exec "{sys.executable}" "$@"',
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    lines = sorted(f"{digest}  {name}" for name, digest in BUILT.items())
    (tmp_path / "built.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    tries = tmp_path / "tries"
    step = _named_step(release, "verify", "Check PyPI lists the built files")
    env = {
        "PATH": f"{tools}:/usr/bin:/bin",
        "GITHUB_REF_NAME": "v1.2.3",
        "TRIES": str(tries),
        "REPLIES": str(replies),
    }
    result = _bash_step(tmp_path, step["run"], env)
    return result, int(tries.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("answers", "passed", "tries"),
    [
        ([_pypi_answer(BUILT)], True, 1),
        ([None, _pypi_answer(BUILT)], True, 2),
        ([_pypi_answer({WHEEL: BUILT[WHEEL]}), _pypi_answer(BUILT)], True, 2),
        ([_pypi_answer({WHEEL: BUILT[WHEEL]})], False, 10),
        ([None], False, 10),
        ([_pypi_answer({**BUILT, WHEEL: "c" * 64})], False, 1),
        ([_pypi_answer({WHEEL: "c" * 64})], False, 1),
        ([_pypi_answer({**BUILT, "other-1.2.3.tar.gz": "d" * 64})], False, 1),
    ],
    ids=[
        "listed_at_once",
        "version_not_there_yet",
        "file_not_listed_yet",
        "file_never_listed",
        "version_never_there",
        "wrong_digest",
        "wrong_digest_and_a_file_missing",
        "file_that_was_not_built",
    ],
)
def test_the_pypi_check_waits_only_for_files_that_are_not_listed_yet(
    release, tmp_path, answers, passed, tries
) -> None:
    result, made = _run_pypi_check(release, tmp_path, answers)
    assert (result.returncode == 0) is passed, result.stdout + result.stderr
    assert made == tries
    if not passed and tries == 1:
        assert "another digest" in result.stdout


def _bash_step(tmp_path: Path, script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not installed")
    return subprocess.run(  # noqa: S603
        [bash, "-eo", "pipefail", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_main_check_fails_with_a_clear_message_when_every_fetch_fails(
    release, tmp_path
) -> None:
    """A fetch that fails 5 times is reported as such, not as a commit that is off main."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "git": "exit 1",
        "timeout": 'shift; exec "$@"',
        "sleep": "exit 0",
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    step = _named_step(release, "build", "Check the tagged commit is on main")
    env = {"PATH": f"{tools}:/usr/bin:/bin", "GITHUB_SHA": "abc123"}
    result = _bash_step(tmp_path, step["run"], env)
    assert result.returncode == 1
    assert "The fetch of main failed 5 times" in result.stdout
    assert "is not on main" not in result.stdout


@pytest.mark.parametrize(
    ("changelog", "found"),
    [
        ("# Changelog\n\n## [1.2.3] - 2026-01-01\n", True),
        ("# Changelog\n\n## [1x2x3] - 2026-01-01\n", False),
        ("# Changelog\n\n ## [1.2.3] - 2026-01-01\n", False),
        ("# Changelog\n\n## [1.2.30] - 2026-01-01\n", False),
        ("# Changelog\n", False),
    ],
)
def test_the_changelog_check_matches_the_heading_as_fixed_text_at_the_line_start(
    release, tmp_path, changelog, found
) -> None:
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    step = _named_step(release, "build", "Check the changelog has a section for the version")
    env = {"PATH": "/usr/bin:/bin", "VERSION": "1.2.3"}
    result = _bash_step(tmp_path, step["run"], env)
    assert (result.returncode == 0) is found, result.stdout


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
    assert "The owner pushes the tag." in section
    assert "An unattended run, such as a scheduled job, never publishes." in section
    assert '"Protect release tags"' in section
    assert '"Restrict release tag creation to owner"' in section


UV_RUN = re.compile(r"uv run --no-project python\s")
BUILD_UV_COMMANDS = (
    UV_RUN,
    re.compile(r"uv sync --locked --only-group build --no-install-project$"),
    re.compile(r"uv build --no-build-isolation --out-dir dist/packages$"),
)
CHECK_DIST_UV_COMMANDS = (
    re.compile(r"uv run --locked --only-group readme python scripts/check_pypi_readme_links\.py "),
    re.compile(r'uv venv "\$RUNNER_TEMP/smoke"$'),
    re.compile(r'uv pip install --python "\$RUNNER_TEMP/smoke" dist/packages/\*\.whl$'),
)
FORBIDDEN = re.compile(
    r"\buvx\b|\buv\s+tool\b|(?<!uv )\bpip3?\b|--with\b|--group[ =]|--all-|--extra|--dev"
    r"|--only-dev|--only-group[ =]dev|(?<!\S)-w\b|\\$"
)


def uv_problems(job: dict[str, Any], allowed: tuple[re.Pattern[str], ...]) -> list[str]:
    """Each non-comment command of a job that calls uv in a way that is not allowed."""
    problems = []
    for step in job.get("steps", []):
        for line in _commands(step):
            if FORBIDDEN.search(line):
                problems.append(f"forbidden: {line}")
            for call in re.finditer(r"(?<![\w-])uv\b[^;&|)]*", line):
                text = call.group(0).strip()
                if not any(pattern.match(text) for pattern in allowed):
                    problems.append(f"not allowed: {text}")
    return problems


def test_the_build_job_installs_no_development_package_and_runs_nothing_after_the_build(
    release,
) -> None:
    build = release["jobs"]["build"]
    assert uv_problems(build, BUILD_UV_COMMANDS) == []
    steps = build["steps"]
    names = [s.get("name") for s in steps]
    install = _named_step(release, "build", "Install the build backend")
    assert not {"if", "continue-on-error"} & set(install)
    assert _commands(install) == ["uv sync --locked --only-group build --no-install-project"]
    assert names.index("Install the build backend") < names.index("Build")
    built = names.index("Build")
    after = [s.get("name") or s.get("uses", "").split("@")[0] for s in steps[built + 1 :]]
    assert after == [REMOVE_GITIGNORE, WRITE_SUMS, "actions/upload-artifact"]
    for step in steps[built + 1 :]:
        assert "uv " not in str(step.get("run", "")), step


@pytest.mark.parametrize(
    "line",
    [
        "uv run python scripts/x.py",
        "uv sync --locked",
        "uv run --no-project --with x python y.py",
        "uv tool run x",
        "uvx x",
        "pip install x",
        "uv sync --locked --only-group build --group=dev --no-install-project",
        "uv run --no-project --group dev python y.py",
        "uv build",
        "uv run --no-project script.py",
        "uv run --no-project -w x python y.py",
        "uv run --no-project python y.py --only-dev",
        "uv sync --locked --only-group dev --no-install-project",
        "uv build --no-build-isolation --out-dir dist/packages --build-isolation",
        "uv run --no-project python y.py \\",
    ],
)
def test_the_build_allowlist_finds_a_call_that_may_install_a_development_package(
    release, line
) -> None:
    workflow = copy.deepcopy(release)
    _named_step(workflow, "build", "Check the version files agree")["run"] = line
    assert uv_problems(workflow["jobs"]["build"], BUILD_UV_COMMANDS) != []


@pytest.mark.parametrize(
    "change",
    [
        lambda step: step.update(run="# " + step["run"]),
        lambda step: step.update({"if": False}),
        lambda step: step.update({"continue-on-error": True}),
    ],
    ids=["comment_out", "if", "continue"],
)
def test_a_build_backend_step_that_does_not_run_is_found(release, change) -> None:
    workflow = copy.deepcopy(release)
    change(_named_step(workflow, "build", "Install the build backend"))
    install = _named_step(workflow, "build", "Install the build backend")
    assert {"if", "continue-on-error"} & set(install) or _commands(install) != [
        "uv sync --locked --only-group build --no-install-project"
    ]


def test_the_permissions_of_the_workflow_and_each_job(release) -> None:
    assert release["permissions"] == {"contents": "read"}
    wanted = {
        "build": {"contents": "read"},
        "check-dist": {"contents": "read"},
        "publish": {"id-token": "write"},
        "github-release": {"contents": "write"},
        "verify": {"contents": "read"},
    }
    assert set(release["jobs"]) == set(wanted) | {"ci"}
    for name, permissions in wanted.items():
        assert release["jobs"][name]["permissions"] == permissions, name
    assert "permissions" not in release["jobs"]["ci"]


def test_every_setup_uv_pins_the_version_and_the_release_ones_use_no_cache() -> None:
    release_steps = [
        s
        for job in _load(RELEASE)["jobs"].values()
        for s in job.get("steps", [])
        if "setup-uv" in s.get("uses", "")
    ]
    assert len(release_steps) == 2
    for step in release_steps:
        assert step["uses"].startswith(
            "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951"
        )
        assert step["with"]["version"] == "0.13.6"
        assert step["with"]["enable-cache"] is False
    ci_steps = [
        s
        for job in _load(CI)["jobs"].values()
        for s in job.get("steps", [])
        if "setup-uv" in s.get("uses", "")
    ]
    assert ci_steps
    for step in ci_steps:
        assert step["with"]["version"] == "0.13.6"


def test_the_checking_jobs_wait_only_for_the_build(release) -> None:
    assert _needs(release["jobs"]["check-dist"]) == ["build"]


def test_check_dist_installs_only_the_readme_group_and_no_dev_group(release) -> None:
    check_dist = release["jobs"]["check-dist"]
    assert uv_problems(check_dist, CHECK_DIST_UV_COMMANDS) == []
    assert "uv sync" not in _runs(check_dist)
    assert "--only-group readme" in _runs(check_dist)


def test_check_dist_checks_the_files_against_the_sums_of_the_build_before_it_uses_them(
    release,
) -> None:
    steps = release["jobs"]["check-dist"]["steps"]
    names = [s.get("name") for s in steps]
    download = next(i for i, s in enumerate(steps) if "download-artifact" in s.get("uses", ""))
    check = names.index(CHECK_DIST_SUMS)
    assert download < check
    assert check == download + 1
    for later in steps[check + 1 :]:
        assert later.get("name") != CHECK_DIST_SUMS
    step = steps[check]
    assert not {"if", "continue-on-error"} & set(step)
    assert step["env"] == {"SUMS_SHA256": "${{ needs.build.outputs.sums_sha256 }}"}
    for command in CHECK_SUMS_COMMANDS:
        assert command in _commands(step)
    assert step["run"] == _named_step(release, "publish", CHECK_SUMS)["run"]


def test_verify_checks_sha256sums_against_the_hash_of_the_build_first(release) -> None:
    verify = release["jobs"]["verify"]
    first_run = next(s for s in verify["steps"] if "run" in s)
    download = next(
        i for i, s in enumerate(verify["steps"]) if "download-artifact" in s.get("uses", "")
    )
    assert verify["steps"][download + 1] is first_run
    assert not {"if", "continue-on-error"} & set(verify["steps"][download])
    assert first_run["name"] == VERIFY_SUMS
    assert not {"if", "continue-on-error"} & set(first_run)
    assert first_run["env"] == {"SUMS_SHA256": "${{ needs.build.outputs.sums_sha256 }}"}
    commands = _commands(first_run)
    for command in CHECK_SUMS_COMMANDS[:3]:
        assert command in commands
    assert commands.index(CHECK_SUMS_COMMANDS[1]) < commands.index(
        "sort dist/SHA256SUMS > built.txt"
    )


def test_the_groups_of_the_project() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    groups = data["dependency-groups"]
    assert groups["build"] == data["build-system"]["requires"]
    assert groups["readme"] == ["markdown-it-py>=3.0.0"]


def test_the_jobs_that_use_the_files_need_build_and_fail_without_its_hash(release) -> None:
    for name in ("publish", "github-release", "check-dist", "verify"):
        job = release["jobs"][name]
        assert "build" in _needs(job), name
        step = _named_step(release, name, SUMS_STEPS[name])
        assert step["env"] == {"SUMS_SHA256": "${{ needs.build.outputs.sums_sha256 }}"}


def _hash_env(tmp_path: Path, sums: str | None = None) -> dict[str, str]:
    value = sums
    if value is None:
        out = subprocess.run(  # noqa: S603
            ["sha256sum", "dist/SHA256SUMS"],  # noqa: S607
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )
        value = out.stdout.split()[0]
    return {"PATH": "/usr/bin:/bin", "SUMS_SHA256": value}


SUMS_STEPS = {
    "publish": CHECK_SUMS,
    "github-release": CHECK_SUMS,
    "check-dist": CHECK_DIST_SUMS,
    "verify": VERIFY_SUMS,
}


@pytest.mark.parametrize("job_name", list(SUMS_STEPS))
@pytest.mark.parametrize(
    ("hash_of", "passed"),
    [("build", True), ("", False), ("0" * 64, False), ("rewritten", False)],
    ids=["same_hash", "empty_hash", "another_hash", "files_and_sums_rewritten_together"],
)
def test_the_check_of_a_job_compares_sha256sums_with_the_hash_of_the_build(
    release, tmp_path, job_name, hash_of, passed
) -> None:
    _gnu_tools_or_skip(tmp_path)
    packages = tmp_path / "dist" / "packages"
    packages.mkdir(parents=True)
    for name in (WHEEL, SDIST):
        (packages / name).write_text(name, encoding="utf-8")
    output = tmp_path / "out.txt"
    env = {"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}
    result = _bash_step(tmp_path, _named_step(release, "build", WRITE_SUMS)["run"], env)
    assert result.returncode == 0, result.stderr
    built_hash = output.read_text(encoding="utf-8").strip().removeprefix("sums_sha256=")
    if hash_of == "rewritten":
        # A later job swaps a wheel and writes a SHA256SUMS that matches it.
        (packages / WHEEL).write_text("swapped", encoding="utf-8")
        write = _named_step(release, "build", WRITE_SUMS)["run"]
        result = _bash_step(tmp_path, write, env)
        assert result.returncode == 0, result.stderr
    value = built_hash if hash_of in ("build", "rewritten") else hash_of
    step = _named_step(release, job_name, SUMS_STEPS[job_name])
    result = _bash_step(tmp_path, step["run"], _hash_env(tmp_path, value))
    assert (result.returncode == 0) is passed, result.stdout + result.stderr
    if not passed:
        assert "SHA256SUMS" in result.stdout


def test_the_build_job_writes_the_hash_of_sha256sums_as_an_output(release, tmp_path) -> None:
    _gnu_tools_or_skip(tmp_path)
    packages = tmp_path / "dist" / "packages"
    packages.mkdir(parents=True)
    for name in (WHEEL, SDIST):
        (packages / name).write_text(name, encoding="utf-8")
    output = tmp_path / "out.txt"
    env = {"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}
    result = _bash_step(tmp_path, _named_step(release, "build", WRITE_SUMS)["run"], env)
    assert result.returncode == 0, result.stderr
    want = _hash_env(tmp_path)["SUMS_SHA256"]
    assert output.read_text(encoding="utf-8") == f"sums_sha256={want}\n"


def test_every_checkout_keeps_no_credentials(release) -> None:
    for name, job in release["jobs"].items():
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False, name


def test_a_failing_sha256sum_stops_the_step_that_writes_the_hash(release, tmp_path) -> None:
    _gnu_tools_or_skip(tmp_path)
    packages = tmp_path / "dist" / "packages"
    packages.mkdir(parents=True)
    for name in (WHEEL, SDIST):
        (packages / name).write_text(name, encoding="utf-8")
    tools = tmp_path / "bin"
    tools.mkdir()
    # sha256sum works for the package files and fails for the hash of SHA256SUMS.
    (tools / "sha256sum").write_text(
        '#!/bin/sh\ncase "$*" in *dist/SHA256SUMS*) exit 1;; esac\nexec /usr/bin/env -i '
        'PATH=/usr/bin:/bin sha256sum "$@"\n',
        encoding="utf-8",
    )
    (tools / "sha256sum").chmod(0o755)
    step = _named_step(release, "build", WRITE_SUMS)
    env = {"PATH": f"{tools}:/usr/bin:/bin", "GITHUB_OUTPUT": str(tmp_path / "out.txt")}
    script = step["run"]
    result = _bash_step(tmp_path, script, env)
    assert result.returncode != 0
    assert "sums_sha256=" not in (tmp_path / "out.txt").read_text(encoding="utf-8")


def test_jobs_after_the_build_run_no_uv_pip_or_tool_download(release) -> None:
    for name in ("publish", "github-release", "verify"):
        assert uv_problems(release["jobs"][name], ()) == [], name


@pytest.mark.parametrize(
    "line",
    [
        "uv run python scripts/check_pypi_readme_links.py x",
        "uv run --locked --only-group readme --with x python scripts/check_pypi_readme_links.py x",
        "uv sync --locked --only-group readme",
        "uvx x",
        "pip install x",
        "uv run --locked --only-group dev python scripts/check_pypi_readme_links.py x",
        'uv pip install --python "$RUNNER_TEMP/smoke" dist/packages/*.whl --extra dev',
    ],
)
def test_the_check_dist_allowlist_finds_a_call_that_is_not_allowed(release, line) -> None:
    workflow = copy.deepcopy(release)
    _named_step(workflow, "check-dist", "Check the README links in the built packages")["run"] = (
        line
    )
    assert uv_problems(workflow["jobs"]["check-dist"], CHECK_DIST_UV_COMMANDS) != []


def test_the_no_cache_setup_uv_steps_are_in_build_and_check_dist_and_build_has_no_cache(
    release,
) -> None:
    for name in ("build", "check-dist"):
        steps = [s for s in release["jobs"][name]["steps"] if "setup-uv" in s.get("uses", "")]
        assert len(steps) == 1, name
        assert steps[0]["with"] == {"version": "0.13.6", "enable-cache": False}, name
    for name, job in release["jobs"].items():
        for step in job.get("steps", []):
            assert "actions/cache" not in step.get("uses", ""), name
