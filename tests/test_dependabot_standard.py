"""The repo follows version 1 of the Dependabot standard.

These tests read the config, the two workflows, the copied review script and pyproject.toml.
A change to the rules that keep an update from merging with no person fails here.
"""

import hashlib
import json
import re
import tomllib
from importlib.metadata import requires, version
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "dependabot_review.py"
SOURCE = ROOT / "scripts" / "dependabot_review.SOURCE.json"
CONFIG = ROOT / ".github" / "dependabot.yml"
POLICY = ROOT / ".github" / "workflows" / "dependabot-policy.yml"
AUTO_MERGE = ROOT / ".github" / "workflows" / "dependabot-auto-merge.yml"
TRUSTED = ["ruff", "pytest", "pytest-cov", "pytest-xdist", "hypothesis"]
HTTPX_IGNORE = [{"dependency-name": "httpx", "versions": [">=0.29"]}]


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _on(workflow: dict) -> dict:
    # PyYAML reads the key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def _run(workflow: dict, job: str) -> str:
    return "\n".join(s.get("run", "") for s in workflow["jobs"][job]["steps"])


def test_review_script_matches_the_standard():
    recorded = json.loads(SOURCE.read_text(encoding="utf-8"))
    assert recorded["file"] == "dependabot_review.py"
    assert hashlib.sha256(SCRIPT.read_bytes()).hexdigest() == recorded["sha256"]


def test_dev_tools_are_a_dependency_group_not_an_extra():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "optional-dependencies" not in project["project"]
    group = {re.split(r"[<>=!~;\s\[]", d)[0] for d in project["dependency-groups"]["dev"]}
    assert set(TRUSTED) <= group


def test_config_schedule_cooldown_and_groups():
    updates = {u["package-ecosystem"]: u for u in _load(CONFIG)["updates"]}
    assert set(updates) == {"uv", "github-actions"}
    uv, actions = updates["uv"], updates["github-actions"]
    assert uv["schedule"] == {"interval": "weekly", "day": "monday"}
    assert actions["schedule"] == {"interval": "weekly", "day": "wednesday"}
    assert uv["cooldown"] == {"default-days": 4}
    assert actions["cooldown"] == {"default-days": 7}
    assert list(uv["groups"]) == ["dev-minor-and-patch", "runtime-minor-and-patch"]
    assert uv["groups"]["dev-minor-and-patch"]["patterns"] == TRUSTED
    assert uv["groups"]["runtime-minor-and-patch"]["patterns"] == ["*"]
    for group in uv["groups"].values():
        assert group["update-types"] == ["minor", "patch"]
    assert list(actions["groups"]) == ["actions-minor-and-patch"]
    assert actions["groups"]["actions-minor-and-patch"]["patterns"] == ["*"]
    assert actions["groups"]["actions-minor-and-patch"]["update-types"] == ["minor", "patch"]
    assert uv["commit-message"]["prefix"] == "build"
    assert uv.get("ignore", []) in ([], HTTPX_IGNORE)
    assert "ignore" not in actions
    assert actions["commit-message"]["prefix"] == "ci"


def test_the_httpx_ignore_lasts_only_while_pytest_httpx_needs_httpx_0_28():
    # The installed pytest-httpx tells which httpx it accepts. The test reads it only when it
    # is the locked version, so the job that installs the newest versions skips this test.
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [locked] = [p["version"] for p in lock["package"] if p["name"] == "pytest-httpx"]
    if version("pytest-httpx") != locked:
        pytest.skip("the installed pytest-httpx is not the locked one")
    specifiers = [
        Requirement(r).specifier
        for r in requires("pytest-httpx") or []
        if Requirement(r).name == "httpx"
    ]
    # With no httpx requirement left, pytest-httpx accepts every httpx.
    accepts_0_29 = all(s.contains("0.29.0") for s in specifiers)
    uv = {u["package-ecosystem"]: u for u in _load(CONFIG)["updates"]}["uv"]
    if accepts_0_29:
        assert "ignore" not in uv, (
            f"pytest-httpx {locked} accepts httpx 0.29. Remove the httpx ignore from "
            ".github/dependabot.yml and from the exceptions of the Dependabot standard."
        )
    else:
        assert uv.get("ignore") == HTTPX_IGNORE


def test_policy_workflow_reads_the_base_and_never_writes():
    workflow = _load(POLICY)
    assert _on(workflow)["pull_request"]["branches"] == ["main"]
    assert workflow["permissions"] == {"contents": "read", "pull-requests": "read"}
    job = workflow["jobs"]["dependabot-policy"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    checkout = job["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    run = _run(workflow, "dependabot-policy")
    assert "--apply" not in run
    assert "APPROVE" not in POLICY.read_text(encoding="utf-8")


def test_auto_merge_workflow_runs_after_checks_with_job_level_concurrency():
    workflow = _load(AUTO_MERGE)
    trigger = _on(workflow)["workflow_run"]
    assert trigger["branches"] == ["dependabot/uv/**"]
    assert trigger["types"] == ["completed"]
    names = {_load(p)["name"] for p in ROOT.glob(".github/workflows/*.yml")}
    assert set(trigger["workflows"]) <= names
    assert set(trigger["workflows"]) == {"dependabot-policy", "CI", "codeql", "dependency-review"}
    assert "concurrency" not in workflow
    job = workflow["jobs"]["review-and-merge"]
    assert job["concurrency"]["cancel-in-progress"] is False
    assert "startsWith(github.event.workflow_run.head_branch, 'dependabot/uv/')" in job["if"]
    assert job["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
        "checks": "read",
        "actions": "read",
    }
    assert job["steps"][0]["with"]["ref"] == "main"
    assert workflow["permissions"] == {"contents": "read"}
    assert "pull_request" not in _on(workflow)
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert job["steps"][1]["with"] == {"version": "0.13.6", "enable-cache": False}
    for guard in (
        "workflow_run.event == 'pull_request'",
        "workflow_run.conclusion == 'success'",
        "head_repository.full_name == github.repository",
    ):
        assert guard in job["if"]
    assert "--apply" in _run(workflow, "review-and-merge")
    assert "APPROVE" not in AUTO_MERGE.read_text(encoding="utf-8")


def test_both_workflows_name_the_same_trusted_tools_and_required_checks():
    policy = _run(_load(POLICY), "dependabot-policy")
    merge = _run(_load(AUTO_MERGE), "review-and-merge")
    for text in (policy, merge):
        assert '--package "cja-audit-log-monitor"' in text
        assert re.findall(r'--trusted "([^"]+)"', text) == TRUSTED
        assert '--required-check "dependabot-policy"' in text
        assert '--required-check "Build package"' in text
        assert '--required-check "Lowest dependency floors"' in text
        assert '--required-check "Newest dependency versions"' in text
        assert '--required-check "dependency-review"' in text
    checks = re.findall(r'--required-check "([^"]+)"', policy)
    assert checks == re.findall(r'--required-check "([^"]+)"', merge)
    for name in ("Test (Python 3.11)", "Test (Python 3.14)", "analyze (python, none)"):
        assert name in checks


def test_ci_pins_uv():
    ci = _load(ROOT / ".github" / "workflows" / "ci.yml")
    for job in ci["jobs"].values():
        for step in job["steps"]:
            if step.get("uses", "").startswith("astral-sh/setup-uv@"):
                assert step["with"]["version"] == "0.13.6"


def test_no_file_installs_the_dev_tools_as_an_extra():
    paths = [
        *ROOT.glob(".github/workflows/*.yml"),
        *ROOT.glob("scripts/*.py"),
        *ROOT.glob("scripts/*.sh"),
        *ROOT.glob("docs/*.md"),
        ROOT / "README.md",
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "--extra dev" not in text, path
        assert '".[dev]"' not in text, path
        assert "--all-extras" not in text, path
