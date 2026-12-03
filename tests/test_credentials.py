"""The credential lookup: one source wins whole, in the order of the standard."""

import json
import logging
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml
from click.testing import CliRunner

from cja_audit_log_monitor import __version__, cli
from cja_audit_log_monitor.cli import main
from cja_audit_log_monitor.config import ConfigError, load_config, load_config_with_report
from cja_audit_log_monitor.credentials import (
    NO_CREDENTIAL,
    CredentialError,
    Source,
    mask_client_id,
    mask_secret,
    profile_path,
)
from cja_audit_log_monitor.tui.app import CJAAuditApp
from cja_audit_log_monitor.tui.state import AppState
from cja_audit_log_monitor.utils import display_path

from .test_standard_cases import assert_shape

A = {
    "org_id": "A1B2C3D4E5F6A7B8C9D0E1F2@AdobeOrg",
    "client_id": "aaaa1111bbbb2222cccc3333dddd4444",
    "secret": "fake-secret-A-not-a-credential-0001",
    "scopes": "openid,AdobeID,additional_info.projectedProductContext",
}
B = {
    "org_id": "B9B8B7B6B5B4B3B2B1B0BABB@AdobeOrg",
    "client_id": "bbbb5555cccc6666dddd7777eeee8888",
    "secret": "fake-secret-B-not-a-credential-0002",
    "scopes": "openid,AdobeID,read_organizations",
}
IMS = "https://ims-na1.adobelogin.com/ims/token/v3"


def write_profile(name: str, values: dict, mode: int = 0o600) -> Path:
    path = Path.home() / ".cja" / "orgs" / name / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values) if isinstance(values, dict) else values)
    path.chmod(mode)
    return path


def set_env(monkeypatch, values: dict) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name.upper(), value)


def write_dotenv(values: dict, mode: int = 0o600) -> Path:
    path = Path(".env")
    path.write_text("".join(f"{name.upper()}={value}\n" for name, value in values.items()))
    path.chmod(mode)
    return path


def write_config(path: Path, values: dict) -> Path:
    path.write_text(json.dumps(values))
    path.chmod(0o600)
    return path


def credential(settings) -> dict:
    return {
        "org_id": settings.org_id,
        "client_id": settings.client_id,
        "secret": settings.secret.get_secret_value(),
        "scopes": settings.scopes,
    }


class TestMasks:
    def test_client_id(self) -> None:
        assert mask_client_id("aaaa1111bbbb2222cccc3333dddd4444") == "aaaa****4444"
        assert mask_client_id("abcdefghi") == "abcd****fghi"
        assert mask_client_id("abcdefgh") == "****"
        assert mask_client_id("") == "(not set)"

    def test_secret_never_shows_its_length(self) -> None:
        assert mask_secret("abc") == mask_secret("a" * 40) == "****"
        assert mask_secret("") == "(not set)"

    def test_a_source_does_not_show_its_values(self) -> None:
        assert "fake-secret" not in repr(Source(kind="environment", name="x", values=A))


class TestLookupOrder:
    """Highest first: --profile or -c, CJA_PROFILE, environment, .env, default config."""

    def test_nothing_set_is_no_error_and_no_credential(self) -> None:
        settings, report = load_config_with_report()
        assert report.winner is None and report.sources == []
        assert credential(settings) == dict.fromkeys(A, "")
        assert report.problems() == [{"code": "no_credential", "message": NO_CREDENTIAL}]

    def test_the_default_config_file_is_the_last_place(self, tmp_path) -> None:
        write_config(tmp_path / "config.yaml", A)
        settings, report = load_config_with_report()
        assert report.winner.kind == "default_config"
        assert credential(settings) == A

    def test_dotenv_beats_the_default_config_file(self, tmp_path) -> None:
        write_config(tmp_path / "config.yaml", B)
        write_dotenv(A)
        settings, report = load_config_with_report()
        assert [(s.kind, s.used, s.skipped) for s in report.sources] == [
            ("dotenv", True, None),
            ("default_config", False, "lower_priority"),
        ]
        assert credential(settings) == A

    def test_environment_beats_dotenv(self, tmp_path, monkeypatch) -> None:
        write_dotenv(B)
        set_env(monkeypatch, A)
        settings, report = load_config_with_report()
        assert report.winner.kind == "environment"
        assert credential(settings) == A

    def test_environment_names_can_be_lower_case(self, monkeypatch) -> None:
        for name, value in A.items():
            monkeypatch.setenv(name, value)
        assert credential(load_config()) == A

    def test_the_profile_variable_beats_the_environment(self, monkeypatch) -> None:
        path = write_profile("prod", A)
        set_env(monkeypatch, B)
        monkeypatch.setenv("CJA_PROFILE", "prod")
        settings, report = load_config_with_report()
        winner = report.winner
        assert (winner.kind, winner.profile, winner.path) == ("profile_variable", "prod", path)
        assert credential(settings) == A

    def test_the_profile_variable_is_listed_below_a_profile_flag(self, monkeypatch) -> None:
        write_profile("prod", A)
        write_profile("other", B)
        monkeypatch.setenv("CJA_PROFILE", "other")
        settings, report = load_config_with_report(profile="prod")
        assert [(s.kind, s.profile, s.used, s.skipped) for s in report.sources] == [
            ("flag_profile", "prod", True, None),
            ("profile_variable", "other", False, "lower_priority"),
        ]
        assert credential(settings) == A

    @pytest.mark.parametrize("content", [None, "{not json", "[]", "{}"])
    def test_an_unused_profile_variable_never_fails_the_lookup(self, monkeypatch, content) -> None:
        write_profile("prod", A)
        if content is not None:
            write_profile("other", content)
        monkeypatch.setenv("CJA_PROFILE", "other")
        settings, report = load_config_with_report(profile="prod")
        assert [s.kind for s in report.sources] == ["flag_profile"]
        assert report.problems() == []
        assert credential(settings) == A

    def test_the_profile_variable_is_listed_below_a_config_flag(self, tmp_path, monkeypatch):
        path = write_config(tmp_path / "given.json", A)
        write_profile("other", B)
        monkeypatch.setenv("CJA_PROFILE", "other")
        settings, report = load_config_with_report(path)
        assert [(s.kind, s.used, s.skipped) for s in report.sources] == [
            ("flag_config", True, None),
            ("profile_variable", False, "lower_priority"),
        ]
        assert credential(settings) == A

    @pytest.mark.parametrize("closed", ["file", "folder"])
    def test_an_unused_profile_variable_that_is_closed_is_left_out(
        self, monkeypatch, closed
    ) -> None:
        import os

        write_profile("prod", A)
        path = write_profile("other", B)
        target = path if closed == "file" else path.parent
        target.chmod(0)
        try:
            if os.access(target, os.R_OK):
                pytest.skip("running as a user who can read any file")
            monkeypatch.setenv("CJA_PROFILE", "other")
            settings, report = load_config_with_report(profile="prod")
        finally:
            target.chmod(0o700)
        assert [s.kind for s in report.sources] == ["flag_profile"]
        assert credential(settings) == A

    @pytest.mark.parametrize(
        "other", [B, "{not json", {"ORG_ID": "x"}], ids=["valid", "damaged", "upper"]
    )
    def test_an_unused_profile_variable_gives_no_warning(self, monkeypatch, caplog, other):
        write_profile("prod", A)
        write_profile("other", other, mode=0o644)
        monkeypatch.setenv("CJA_PROFILE", "other")
        with caplog.at_level(logging.WARNING):
            load_config_with_report(profile="prod")
        assert caplog.records == []

    def test_one_profile_named_twice_is_read_once(self, monkeypatch, caplog) -> None:
        write_profile("prod", A, mode=0o644)
        monkeypatch.setenv("CJA_PROFILE", "prod")
        with caplog.at_level(logging.WARNING):
            _, report = load_config_with_report(profile="prod")
        assert [s.kind for s in report.sources] == ["flag_profile"]
        assert len(caplog.records) == 1

    def test_an_invalid_unused_profile_variable_never_fails_the_lookup(self, monkeypatch) -> None:
        write_profile("prod", A)
        monkeypatch.setenv("CJA_PROFILE", "../other")
        settings, report = load_config_with_report(profile="prod")
        assert [s.kind for s in report.sources] == ["flag_profile"]
        assert credential(settings) == A

    def test_an_empty_profile_variable_is_not_set(self, monkeypatch) -> None:
        set_env(monkeypatch, B)
        monkeypatch.setenv("CJA_PROFILE", "")
        assert credential(load_config()) == B

    def test_the_profile_flag_beats_everything(self, tmp_path, monkeypatch) -> None:
        write_profile("prod", A)
        write_profile("other", B)
        monkeypatch.setenv("CJA_PROFILE", "other")
        set_env(monkeypatch, B)
        write_dotenv(B)
        write_config(tmp_path / "config.yaml", B)
        settings, report = load_config_with_report(profile="prod")
        assert [s.kind for s in report.sources] == [
            "flag_profile",
            "profile_variable",
            "environment",
            "dotenv",
            "default_config",
        ]
        assert credential(settings) == A

    def test_the_config_flag_beats_the_environment(self, tmp_path, monkeypatch) -> None:
        path = write_config(tmp_path / "given.json", A)
        monkeypatch.setenv("CJA_PROFILE", "missing")
        set_env(monkeypatch, B)
        settings, report = load_config_with_report(path)
        assert report.winner.kind == "flag_config"
        assert credential(settings) == A

    def test_a_config_flag_file_without_a_credential_gives_way(self, tmp_path, monkeypatch):
        path = write_config(tmp_path / "given.yaml", {"monitor_interval": 30})
        set_env(monkeypatch, A)
        settings, report = load_config_with_report(path)
        assert report.winner.kind == "environment"
        assert credential(settings) == A
        assert settings.monitor_interval == 30

    def test_other_settings_still_come_from_other_sources(self, tmp_path, monkeypatch) -> None:
        write_profile("prod", A)
        write_config(tmp_path / "config.yaml", {**B, "default_days": 3, "monitor_interval": 30})
        monkeypatch.setenv("MONITOR_INTERVAL", "45")
        settings = load_config(profile="prod")
        assert credential(settings) == A
        assert (settings.default_days, settings.monitor_interval) == (3, 45)

    def test_dotenv_is_not_loaded_into_the_environment(self, monkeypatch) -> None:
        write_profile("other", B)
        write_dotenv({**A, "CJA_PROFILE": "other"})
        settings, report = load_config_with_report()
        assert report.winner.kind == "dotenv"
        assert credential(settings) == A

    def test_dotenv_in_a_parent_folder_is_not_read(self, tmp_path, monkeypatch) -> None:
        write_dotenv(A)
        (tmp_path / "sub").mkdir()
        monkeypatch.chdir(tmp_path / "sub")
        assert load_config_with_report()[1].winner is None


class TestOneSourceWinsWhole:
    def test_a_partial_environment_is_an_error(self, tmp_path, monkeypatch) -> None:
        write_config(tmp_path / "config.yaml", B)
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "secret"})
        with pytest.raises(CredentialError) as info:
            load_config()
        assert (info.value.code, info.value.missing) == ("partial_source", ["secret"])
        assert "environment variables" in str(info.value) and "Missing: SECRET." in str(info.value)
        source = info.value.report.sources[0]
        assert (source.used, source.skipped) == (False, "partial")

    def test_no_built_in_scopes(self, tmp_path) -> None:
        path = write_config(tmp_path / "config.yaml", {k: v for k, v in A.items() if k != "scopes"})
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.missing == ["scopes"]
        assert f"config file {path}" in str(info.value).replace("~", str(Path.home()))
        assert "Missing: scopes." in str(info.value)

    def test_an_empty_value_counts_as_missing(self, monkeypatch) -> None:
        set_env(monkeypatch, {**A, "scopes": ""})
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.missing == ["scopes"]

    @pytest.mark.parametrize("scopes", [",", " , ", "  "])
    def test_scopes_that_name_no_scope_count_as_missing(self, monkeypatch, scopes) -> None:
        set_env(monkeypatch, {**A, "scopes": scopes})
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.missing == ["scopes"]

    def test_a_partial_dotenv_is_an_error(self) -> None:
        write_dotenv({"org_id": A["org_id"]})
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.missing == ["client_id", "secret", "scopes"]
        assert ".env file" in str(info.value)

    def test_a_partial_config_flag_file_is_an_error(self, tmp_path, monkeypatch) -> None:
        set_env(monkeypatch, B)
        path = write_config(tmp_path / "given.yaml", {"client_id": "x"})
        with pytest.raises(CredentialError, match="Missing: org_id, secret, scopes"):
            load_config(path)

    def test_a_partial_profile_is_an_error_with_no_fall_back(self, monkeypatch) -> None:
        write_profile("prod", {})
        set_env(monkeypatch, B)
        with pytest.raises(CredentialError) as info:
            load_config(profile="prod")
        assert info.value.missing == list(A)
        assert "profile prod" in str(info.value)

    def test_the_error_never_holds_a_value(self, monkeypatch) -> None:
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "scopes"})
        with pytest.raises(CredentialError) as info:
            load_config()
        text = str(info.value) + repr(info.value.report)
        assert A["secret"] not in text and A["client_id"] not in text


class TestProfiles:
    def test_profile_and_config_together_are_an_error(self, tmp_path) -> None:
        write_profile("prod", A)
        with pytest.raises(CredentialError) as info:
            load_config(tmp_path / "given.yaml", profile="prod")
        assert info.value.code == "profile_and_config_both_given"

    def test_a_missing_profile_is_an_error_with_no_fall_back(self, monkeypatch) -> None:
        set_env(monkeypatch, B)
        with pytest.raises(CredentialError) as info:
            load_config(profile="missing")
        assert info.value.code == "profile_not_found"
        assert f"{display_path(profile_path('missing'))} does not exist" in str(info.value)

    def test_a_profile_that_is_a_folder_is_not_found(self, monkeypatch) -> None:
        """docs/cli.md says so: a profile whose config.json is a folder is not found."""
        set_env(monkeypatch, B)
        path = profile_path("prod")
        path.mkdir(parents=True)
        with pytest.raises(CredentialError) as info:
            load_config(profile="prod")
        assert info.value.code == "profile_not_found"
        assert f"{display_path(path)} does not exist" in str(info.value)

    def test_a_missing_profile_in_the_variable_is_an_error(self, monkeypatch) -> None:
        set_env(monkeypatch, B)
        monkeypatch.setenv("CJA_PROFILE", "missing")
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.code == "profile_not_found"

    @pytest.mark.parametrize("name", ["../other", "..", ".hidden", "a/b", "a\\b", "", "a" * 65])
    def test_an_invalid_name_is_rejected_before_a_path_is_built(self, name: str) -> None:
        with pytest.raises(CredentialError) as info:
            profile_path(name)
        assert info.value.code == "invalid_profile_name"
        with pytest.raises(CredentialError):
            load_config(profile=name)

    def test_the_profile_file_is_never_written(self) -> None:
        path = write_profile("prod", A)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        load_config(profile="prod")
        assert (path.read_bytes(), path.stat().st_mtime_ns) == before
        assert sorted(p.name for p in path.parent.iterdir()) == ["config.json"]

    def test_unknown_upper_case_and_sandbox_keys(self, caplog) -> None:
        write_profile("prod", {**A, "ORG_ID": "x", "note": "y", "sandbox": "dev"})
        with caplog.at_level(logging.DEBUG):
            settings, report = load_config_with_report(profile="prod")
        assert credential(settings) == A
        by_level = {r.levelno: r.getMessage() for r in caplog.records if "config.json" in r.message}
        assert "'ORG_ID' is in upper case and was not read" in by_level[logging.WARNING]
        assert "ignoring unknown key 'note'" in by_level[logging.DEBUG]
        assert "sandbox" not in caplog.text
        assert report.sources[0].as_json()["fields"] == [*A, "sandbox"]

    @pytest.mark.parametrize(
        ("content", "problem"),
        [("{not json", "not valid JSON"), ("[1]", "expected a JSON object at the top level")],
    )
    def test_a_profile_that_cannot_be_parsed_names_the_file(self, content, problem) -> None:
        path = write_profile("prod", content)
        with pytest.raises(ConfigError) as info:
            load_config(profile="prod")
        assert str(info.value) == f"{path}: {problem}"
        assert info.value.summary == f"config.json: {problem}"

    def test_a_profile_that_cannot_be_read_names_the_file(self) -> None:
        import os

        path = write_profile("prod", A, mode=0)
        if os.access(path, os.R_OK):
            pytest.skip("running as a user who can read any file")
        with pytest.raises(ConfigError, match=r"config\.json: cannot be read"):
            load_config(profile="prod")

    def test_an_invalid_value_names_the_profile_file_and_hides_the_value(self) -> None:
        path = write_profile("prod", {**A, "org_id": "not-an-org"})
        with pytest.raises(ConfigError) as info:
            load_config(profile="prod")
        assert str(info.value).startswith(f"{path}: org_id: ")
        assert "not-an-org" not in str(info.value)

    def test_an_invalid_value_in_dotenv_is_named_as_before(self) -> None:
        write_dotenv({**A, "org_id": "not-an-org"})
        with pytest.raises(ConfigError, match=r"^environment or \.env: org_id: "):
            load_config()


@pytest.mark.skipif("sys.platform == 'win32'")
class TestFilesReadableByOthers:
    def _warnings(self, caplog) -> list[str]:
        return [r.getMessage() for r in caplog.records if "readable by other users" in r.message]

    def test_a_profile_gives_one_warning(self, caplog) -> None:
        write_profile("prod", A, mode=0o644)
        load_config(profile="prod")
        assert self._warnings(caplog) == [
            "~/.cja/orgs/prod/config.json is readable by other users (mode 644); "
            "run: chmod 600 ~/.cja/orgs/prod/config.json"
        ]

    def test_a_dotenv_with_a_credential_gives_one_warning(self, caplog) -> None:
        write_dotenv(A, mode=0o640)
        load_config()
        assert len(self._warnings(caplog)) == 1

    def test_a_dotenv_without_a_credential_gives_none(self, caplog) -> None:
        write_dotenv({"monitor_interval": "30"}, mode=0o644)
        assert load_config().monitor_interval == 30
        assert self._warnings(caplog) == []

    def test_private_files_give_none(self, caplog) -> None:
        write_profile("prod", A)
        write_dotenv(B)
        load_config(profile="prod")
        assert self._warnings(caplog) == []


class TestConfigCommand:
    def test_text_shows_the_source_and_masks_the_credential(self, tmp_path) -> None:
        path = write_profile("prod", A)
        write_dotenv(B)
        result = CliRunner().invoke(main, ["--profile", "prod", "cli", "config"])
        assert result.exit_code == 0, result.output
        assert f"Credential source: profile prod ({display_path(path)})" in result.stdout
        assert "Client ID: aaaa****4444" in result.stdout
        assert "Secret: ****" in result.stdout
        assert f"Scopes: {A['scopes']}" in result.stdout
        assert "Not used: .env file (a higher source gave the credential)" in result.stdout
        assert A["secret"] not in result.output and A["client_id"] not in result.output

    def test_text_with_no_credential_exits_1_and_says_how_to_give_one(self) -> None:
        result = CliRunner().invoke(main, ["cli", "config"])
        assert result.exit_code == 1  # as in JSON, where "ok" is false
        assert "Credential source: (none)" in result.stdout
        assert "Secret: (not set)" in result.stdout and "Scopes: (not set)" in result.stdout
        assert "No credential was found." in result.stderr

    def test_text_reports_a_lookup_error_on_stderr(self) -> None:
        result = CliRunner().invoke(main, ["--profile", "missing", "cli", "config"])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert "Error [profile_not_found]: profile 'missing' was not found" in result.stderr

    def test_json_has_the_shared_shape(self, monkeypatch) -> None:
        set_env(monkeypatch, A)
        write_dotenv(B)
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 0, result.output
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document == {
            "schema": "adobe-credentials/v1/config-check",
            "tool": "cja-audit-log-monitor",
            "tool_version": __version__,
            "product": "cja",
            "ok": True,
            "profile": None,
            "sources": [
                {
                    "kind": "environment",
                    "name": "environment variables",
                    "path": None,
                    "used": True,
                    "fields": list(A),
                    "skipped": None,
                },
                {
                    "kind": "dotenv",
                    "name": ".env file",
                    "path": display_path(Path(".env").absolute()),
                    "used": False,
                    "fields": list(A),
                    "skipped": "lower_priority",
                },
            ],
            "credential": {
                "org_id": A["org_id"],
                "client_id": "aaaa****4444",
                "secret_set": True,
                "scopes": A["scopes"],
            },
            "problems": [],
            "notices": [],
        }

    def test_json_with_no_credential(self) -> None:
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document["ok"] is False
        assert document["credential"] == {
            "org_id": None,
            "client_id": None,
            "secret_set": False,
            "scopes": None,
        }
        assert [p["code"] for p in document["problems"]] == ["no_credential"]

    def test_json_reports_a_partial_source_and_exits_1(self, monkeypatch) -> None:
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "scopes"})
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document["ok"] is False
        assert document["sources"][0]["skipped"] == "partial"
        assert document["sources"][0]["missing"] == ["scopes"]
        assert document["problems"][0]["code"] == "partial_source"
        assert document["problems"][0]["missing"] == ["scopes"]
        assert A["secret"] not in result.output

    @pytest.mark.parametrize(
        ("flags", "code"),
        [
            (["--profile", "../x"], "invalid_profile_name"),
            (["--profile", "missing"], "profile_not_found"),
            (["--profile", "prod", "-c", "c.yaml"], "profile_and_config_both_given"),
        ],
    )
    def test_json_reports_profile_errors(self, flags: list[str], code: str) -> None:
        result = CliRunner().invoke(main, [*flags, "cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert [p["code"] for p in document["problems"]] == [code]

    @pytest.mark.parametrize(
        ("source", "problem"),
        [
            ("missing", "does not exist (given with -c)"),
            ("not_json", "not valid YAML or JSON"),
            ("not_an_object", "expected a mapping of settings at the top level"),
            ("folder", "is a folder, not a file"),
            ("profile", "not valid JSON"),
            ("profile_not_an_object", "expected a JSON object at the top level"),
            ("default_config", "not valid YAML or JSON"),
            ("variable", "does not exist (given with CJA_CONFIG_PATH)"),
        ],
    )
    def test_a_file_that_cannot_be_used_is_file_unreadable(
        self, monkeypatch, tmp_path, source: str, problem: str
    ) -> None:
        """The JSON names the file and the problem. The lookup stops at the file."""
        set_env(monkeypatch, B)  # a lower source, which the lookup must not use
        flags: list[str] = []
        path = tmp_path / "given.json"
        if source in ("not_json", "not_an_object"):
            path.write_text('{"org_id": ' if source == "not_json" else "[]")
            path.chmod(0o600)
        if source == "folder":
            path = tmp_path / "folder"
            path.mkdir()
        if source in ("missing", "not_json", "not_an_object", "folder"):
            flags = ["-c", str(path)]
        elif source.startswith("profile"):
            path = write_profile("prod", "{" if source == "profile" else "[1]")
            flags = ["--profile", "prod"]
        elif source == "default_config":
            path = tmp_path / "config.yaml"
            path.write_text("monitor_interval: [1, \n")
            path.chmod(0o600)
        else:
            monkeypatch.setenv("CJA_CONFIG_PATH", str(path))

        result = CliRunner().invoke(main, [*flags, "cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document["ok"] is False
        assert document["sources"] == []
        assert document["credential"]["secret_set"] is False
        assert [p["code"] for p in document["problems"]] == ["file_unreadable"]
        assert document["problems"][0]["message"].startswith(f"{path}: {problem}")

        text = CliRunner().invoke(main, [*flags, "cli", "config"])
        assert text.exit_code == 1
        assert text.stdout == ""
        assert text.stderr.startswith(f"Error [file_unreadable]: {path}: {problem}")


def _token(httpx_mock) -> None:
    httpx_mock.add_response(url=IMS, json={"access_token": "stub-token", "expires_in": 86399})


API = "https://cja.adobe.io/auditlogs/api/v1/auditlogs?pageNumber=0&pageSize=1"
PAGE = {"content": [], "totalElements": 12, "totalPages": 1, "number": 0, "size": 1}


class TestVerifyCommand:
    """The live test reports sign-in and the log fetch separately."""

    def test_json_has_the_shared_shape(self, monkeypatch, httpx_mock) -> None:
        set_env(monkeypatch, A)
        _token(httpx_mock)
        httpx_mock.add_response(url=API, json=PAGE)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 0, result.output
        document = json.loads(result.stdout)
        assert_shape(document, "live-test-v1")
        assert document == {
            "schema": "adobe-credentials/v1/live-test",
            "tool": "cja-audit-log-monitor",
            "tool_version": __version__,
            "product": "cja",
            "ok": True,
            "source": {"kind": "environment", "name": "environment variables"},
            "sign_in": {"ok": True, "code": None, "message": None},
            "product_access": {"ok": True, "code": None, "message": None},
            "org_id": A["org_id"],
            "api_url": "https://cja.adobe.io",
            "total_logs_available": 12,
        }

    def test_text_names_both_steps_and_the_source(self, httpx_mock) -> None:
        write_profile("prod", A)
        _token(httpx_mock)
        httpx_mock.add_response(url=API, json=PAGE)
        result = CliRunner().invoke(main, ["--profile", "prod", "cli", "verify"])
        assert result.exit_code == 0, result.output
        for line in (
            "Connection successful",
            "  Sign-in: ok",
            "  Log fetch: ok",
            f"  Credential: profile prod ({display_path(profile_path('prod'))})",
            f"  Organization: {A['org_id']}",
            "  Total logs available: 12",
        ):
            assert line in result.stdout

    @pytest.mark.parametrize(
        ("status", "body", "code", "message"),
        [
            (400, {"error": "invalid_client", "error_description": "bad id"}, "bad_client_id", ""),
            (
                401,
                {"error": "invalid_client", "error_description": "invalid client_secret parameter"},
                "bad_secret",
                "invalid client_secret parameter",
            ),
            (400, {"error": "invalid_scope", "error_description": "no"}, "scopes_rejected", "no"),
            (400, {"error": "unauthorized_client"}, "sign_in_failed", "unauthorized_client"),
            (400, {}, "sign_in_failed", "HTTP 400"),
            (502, "<html>bad gateway</html>", "sign_in_failed", "<html>bad gateway</html>"),
            (503, "", "sign_in_failed", "HTTP 503"),
            (200, {"page": "login"}, "unreachable", "IMS response had no access_token"),
            (200, "<html>", "unreachable", "IMS returned a non-JSON response"),
        ],
    )
    def test_sign_in_codes(self, monkeypatch, httpx_mock, status, body, code, message) -> None:
        set_env(monkeypatch, A)
        if isinstance(body, str):
            httpx_mock.add_response(url=IMS, status_code=status, text=body)
        else:
            httpx_mock.add_response(url=IMS, status_code=status, json=body)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "live-test-v1")
        assert document["ok"] is False
        assert document["sign_in"]["ok"] is False
        assert document["sign_in"]["code"] == code
        assert message in document["sign_in"]["message"]
        assert document["product_access"] == {"ok": None, "code": None, "message": None}
        assert "total_logs_available" not in document
        assert A["secret"] not in result.output

    def test_adobes_message_is_cut_and_has_no_secret(self, monkeypatch, httpx_mock) -> None:
        set_env(monkeypatch, A)
        text = f"client_secret={A['secret']} " + "x" * 400
        httpx_mock.add_response(
            url=IMS, status_code=400, json={"error": "other", "error_description": text}
        )
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        message = json.loads(result.stdout)["sign_in"]["message"]
        # The status is the tool's own words, so it does not count toward the 200.
        assert message.startswith("HTTP 400: client_secret=*** xxx")
        assert len(message.removeprefix("HTTP 400: ")) == 200
        assert A["secret"] not in result.output

    @pytest.mark.parametrize("status", [429, 500, 503])
    @pytest.mark.parametrize(
        "body", [{"error": "server_error", "error_description": "try later"}, "<html>busy"]
    )
    def test_a_busy_sign_in_names_the_status_and_adobe(
        self, monkeypatch, httpx_mock, status: int, body
    ) -> None:
        """HTTP 429 or a 5xx at sign-in is sign_in_failed, even when the body has error text."""
        set_env(monkeypatch, A)
        answer = {"text": body} if isinstance(body, str) else {"json": body}
        httpx_mock.add_response(url=IMS, status_code=status, is_reusable=True, **answer)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        step = json.loads(result.stdout)["sign_in"]
        assert (step["ok"], step["code"]) == (False, "sign_in_failed")
        assert step["message"].startswith(f"HTTP {status}: ")
        assert step["message"].endswith(
            "The cause can be at Adobe, so wait a few minutes and try again."
        )

        text = CliRunner().invoke(main, ["cli", "verify"])
        shown = " ".join(text.stdout.split())
        assert "try later The cause can be at Adobe" in shown or "busy The cause can be" in shown
        assert "Sign-in: failed (sign_in_failed). Read the message. For HTTP 429" in shown

    @pytest.mark.parametrize("status", [429, 500, 503])
    @pytest.mark.parametrize(
        ("body", "adobe_text"),
        [
            ({"error": "invalid_client", "error_description": "invalid client_secret"}, "secret"),
            ({"error": "invalid_client", "error_description": "unknown client"}, "unknown"),
            ({"error": "invalid_scope", "error_description": "scope not allowed"}, "scope not"),
        ],
    )
    def test_a_busy_sign_in_does_not_blame_the_credential(
        self, monkeypatch, httpx_mock, status: int, body, adobe_text: str
    ) -> None:
        """The status decides first: a 429 or 5xx is sign_in_failed whatever the body says."""
        monkeypatch.setattr("cja_audit_log_monitor.client.time.sleep", lambda s: None)
        set_env(monkeypatch, A)
        httpx_mock.add_response(url=IMS, status_code=status, json=body, is_reusable=True)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        step = json.loads(result.stdout)["sign_in"]
        assert (step["ok"], step["code"]) == (False, "sign_in_failed")
        assert step["message"] == (
            f"HTTP {status}: {body['error_description']} "
            "The cause can be at Adobe, so wait a few minutes and try again."
        )
        assert adobe_text in step["message"]

        text = CliRunner().invoke(main, ["cli", "verify"])
        assert text.exit_code == 1
        shown = " ".join(text.stdout.split())
        assert "Sign-in: failed (sign_in_failed). Read the message. For HTTP 429" in shown
        assert f"OAuth error ({status}): {body['error']} - {body['error_description']}" in shown
        assert "The cause can be at Adobe" in shown
        for blame in ("Check that CLIENT_ID and SECRET", "Copy SCOPES exactly"):
            assert blame not in shown

        other = CliRunner().invoke(main, ["cli", "list"])
        assert other.exit_code == 1
        error = " ".join(other.stderr.split())
        assert f"Authentication error: OAuth error ({status}): {body['error']}" in error
        assert "The cause can be at Adobe" in error
        for blame in ("Check that CLIENT_ID and SECRET", "Copy SCOPES exactly"):
            assert blame not in error
        assert A["secret"] not in result.output + text.output + other.output

    @pytest.mark.parametrize(
        ("answer", "code", "reason"),
        [
            (
                {"status_code": 400, "json": {"error": "invalid_client", "error_description": "x"}},
                "product_check_failed",
                "HTTP 400: x",
            ),
            ({"status_code": 503, "text": ""}, "product_check_failed", "HTTP 503"),
            ({"json": {"page": "login"}}, "unreachable", "IMS response had no access_token"),
            (httpx.ConnectError("down"), "unreachable", "could not reach ims-na1.adobelogin.com"),
        ],
    )
    def test_a_failed_second_sign_in_after_a_401(
        self, monkeypatch, httpx_mock, answer, code: str, reason: str
    ) -> None:
        """The first sign-in worked, so the log fetch fails, and never with no_product_access."""
        set_env(monkeypatch, A)
        _token(httpx_mock)
        if isinstance(answer, Exception):
            httpx_mock.add_exception(answer, url=IMS)
        else:
            httpx_mock.add_response(url=IMS, **answer)
        httpx_mock.add_response(url=API, status_code=401, json={})
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "live-test-v1")
        assert document["sign_in"] == {"ok": True, "code": None, "message": None}
        step = document["product_access"]
        assert (step["ok"], step["code"]) == (False, code)
        assert step["message"].startswith("The tool could not sign in again to fetch the logs. ")
        assert reason in step["message"]

    @pytest.mark.parametrize("status", [401, 403])
    def test_no_product_access(self, monkeypatch, httpx_mock, status: int) -> None:
        set_env(monkeypatch, A)
        httpx_mock.add_response(
            url=IMS, json={"access_token": "t", "expires_in": 86399}, is_reusable=True
        )
        httpx_mock.add_response(url=API, status_code=status, json={}, is_reusable=True)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "live-test-v1")
        assert document["sign_in"] == {"ok": True, "code": None, "message": None}
        assert document["product_access"]["code"] == "no_product_access"
        assert "cannot reach Customer Journey Analytics" in document["product_access"]["message"]
        assert "CJA product profile" in document["product_access"]["message"]

        text = CliRunner().invoke(main, ["cli", "verify"])
        assert text.exit_code == 1
        assert "Connection failed" in text.stdout and "  Sign-in: ok" in text.stdout
        assert "  Log fetch: failed (no_product_access). The credential cannot" in text.stdout

    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            ({"status_code": 429}, "The audit log API answered HTTP 429."),
            ({"status_code": 503}, "The audit log API answered HTTP 503."),
            ({"status_code": 500, "text": "oops"}, "The audit log API answered HTTP 500."),
            ({"status_code": 400, "json": {}}, "The audit log API answered HTTP 400."),
            ({"status_code": 404, "json": {}}, "The audit log API answered HTTP 404."),
            ({"text": "<html>proxy</html>"}, "The tool could not read the answer"),
            ({"json": [1, 2]}, "The tool could not read the answer"),
            ({"json": {"totalElements": 1}}, "The tool could not read the answer"),
        ],
    )
    def test_an_answer_that_shows_neither_access_nor_no_access(
        self, monkeypatch, httpx_mock, answer: dict, message: str
    ) -> None:
        """A 429 or 5xx after the retries, another 4xx, or an answer the tool cannot read."""
        monkeypatch.setattr("cja_audit_log_monitor.client.time.sleep", lambda s: None)
        set_env(monkeypatch, A)
        httpx_mock.add_response(
            url=IMS, json={"access_token": "t", "expires_in": 86399}, is_reusable=True
        )
        httpx_mock.add_response(url=API, is_reusable=True, **answer)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "live-test-v1")
        step = document["product_access"]
        assert (step["ok"], step["code"]) == (False, "product_check_failed")
        assert step["message"].startswith(message)

        text = CliRunner().invoke(main, ["cli", "verify"])
        assert text.exit_code == 1
        assert "  Log fetch: failed (product_check_failed). Adobe answered" in text.stdout

    def test_no_answer_from_the_product_is_unreachable(self, monkeypatch, httpx_mock) -> None:
        monkeypatch.setattr("cja_audit_log_monitor.client.time.sleep", lambda s: None)
        set_env(monkeypatch, A)
        _token(httpx_mock)
        httpx_mock.add_exception(httpx.ConnectTimeout("slow"), url=API, is_reusable=True)
        result = CliRunner().invoke(main, ["cli", "verify", "-F", "json"])
        assert result.exit_code == 1
        step = json.loads(result.stdout)["product_access"]
        assert (step["ok"], step["code"]) == (False, "unreachable")
        assert "could not reach cja.adobe.io" in step["message"]

    def test_a_failed_sign_in_in_text(self, monkeypatch, httpx_mock) -> None:
        set_env(monkeypatch, A)
        httpx_mock.add_response(
            url=IMS, status_code=400, json={"error": "invalid_scope", "error_description": "no"}
        )
        result = CliRunner().invoke(main, ["cli", "verify"])
        assert result.exit_code == 1
        assert "Authentication failed: invalid_scope: no" in result.stdout
        assert "  Sign-in: failed (scopes_rejected). Copy the scopes exactly" in result.stdout
        assert "  Log fetch: not run" in result.stdout

    @pytest.mark.parametrize("fmt", ["table", "json"])
    def test_no_credential_is_an_error_before_any_call(self, fmt: str) -> None:
        result = CliRunner().invoke(main, ["cli", "verify", "-F", fmt])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert "Error [no_credential]: No credential was found." in result.stderr

    def test_other_commands_say_how_to_give_a_credential(self) -> None:
        result = CliRunner().invoke(main, ["cli", "list"])
        assert result.exit_code == 1
        assert result.stderr == f"Error [no_credential]: {NO_CREDENTIAL}\n"

    def test_a_partial_source_stops_every_command(self, monkeypatch) -> None:
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "scopes"})
        result = CliRunner().invoke(main, ["cli", "list"])
        assert result.exit_code == 1
        assert "Error [partial_source]: environment variables:" in result.stderr
        assert "Missing: SCOPES." in result.stderr


class TestTui:
    def test_the_tui_does_not_open_on_a_broken_config_file(self, tmp_path, monkeypatch) -> None:
        set_env(monkeypatch, A)
        path = tmp_path / "config.yaml"
        path.write_text("monitor_interval: [1, \n")
        with patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app:
            result = CliRunner().invoke(main, [])
        assert result.exit_code == 1
        make_app.assert_not_called()
        assert f"Error [file_unreadable]: {path}: not valid YAML" in result.stderr

    def test_the_tui_does_not_open_on_a_lookup_error(self) -> None:
        with patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app:
            result = CliRunner().invoke(main, ["--profile", "missing", "tui"])
        assert result.exit_code == 1
        make_app.assert_not_called()
        assert "Error [profile_not_found]: profile 'missing' was not found" in result.stderr

    def test_the_tui_gets_the_profile_and_the_loaded_settings(self) -> None:
        write_profile("prod", A)
        app = MagicMock(return_code=0)
        with (
            patch("cja_audit_log_monitor.tui.CJAAuditApp", return_value=app) as make_app,
            patch.object(cli, "exit_without_waiting_for_workers"),
        ):
            result = CliRunner().invoke(main, ["--profile", "prod"])
        assert result.exit_code == 0, result.output
        args, kwargs = make_app.call_args
        assert args == (None,) and kwargs["profile"] == "prod"
        assert credential(kwargs["settings"]) == A

    def test_warnings_from_the_first_load_go_to_the_app(self, tmp_path) -> None:
        """The settings are loaded before the TUI opens, where stderr is still on screen."""
        path = tmp_path / "config.yaml"
        path.write_text("monitor_intervall: 30\n")
        path.chmod(0o644)
        with (
            patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app,
            patch.object(cli, "exit_without_waiting_for_workers"),
        ):
            make_app.return_value.return_code = 0
            cli.run_tui(path)
        kept = make_app.call_args.kwargs["startup_warnings"]
        assert [severity for _, severity in kept] == ["warning", "warning"]
        assert "chmod 600" in kept[0][0]
        assert "ignoring unknown setting 'monitor_intervall'" in kept[1][0]

    async def test_the_app_shows_those_warnings_as_toasts(self, mock_app_state) -> None:
        app = CJAAuditApp(startup_warnings=[("from the first load", "warning")])
        app.state = mock_app_state
        async with app.run_test(size=(140, 40), notifications=True) as pilot:
            await pilot.pause()
            shown = [note.message for note in app._notifications]
        assert shown.count("from the first load") == 1

    def test_the_state_uses_settings_that_are_already_loaded(self, monkeypatch) -> None:
        write_profile("prod", A)
        settings = load_config(profile="prod")
        set_env(monkeypatch, B)
        state = AppState(profile="prod", settings=settings)
        assert state.settings is settings

    def test_the_state_loads_and_reloads_with_the_profile(self, monkeypatch) -> None:
        write_profile("prod", A)
        set_env(monkeypatch, B)
        state = AppState(profile="prod")
        assert credential(state.settings) == A
        write_profile("prod", B)
        state.reload_settings()
        assert credential(state.settings) == B

    def test_a_lookup_error_leaves_the_state_without_a_credential(self, monkeypatch) -> None:
        set_env(monkeypatch, B)
        state = AppState(profile="missing")
        assert not state.settings.is_oauth_configured()
        assert "profile 'missing' was not found" in (state.config_error_summary or "")


class TestReviewFixes:
    def test_dotenv_values_are_read_as_written(self, monkeypatch) -> None:
        """A ``${NAME}`` in .env is not replaced from the environment or from the file."""
        monkeypatch.setenv("OTHER_SECRET", "from-the-environment")
        write_dotenv({**A, "secret": "abc${OTHER_SECRET}def${ORG_ID}"})
        settings = load_config()
        assert settings.secret.get_secret_value() == "abc${OTHER_SECRET}def${ORG_ID}"

    @pytest.mark.skipif("sys.platform == 'win32'", reason="names differ only by case")
    @pytest.mark.parametrize("value", ["", "another-value"])
    def test_a_lower_case_variable_does_not_replace_the_real_one(
        self, monkeypatch, value: str
    ) -> None:
        set_env(monkeypatch, A)
        monkeypatch.setenv("secret", value)
        assert load_config().secret.get_secret_value() == A["secret"]

    def test_a_dotenv_file_that_goes_away_is_a_config_error(self, monkeypatch) -> None:
        from cja_audit_log_monitor import credentials

        write_dotenv(A)
        monkeypatch.setattr(
            credentials, "warn_if_not_private", MagicMock(side_effect=FileNotFoundError())
        )
        with pytest.raises(ConfigError, match=r"^\.env cannot be read"):
            load_config()


def notice_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "[variable_name_case]" in r.getMessage()]


def write_dotenv_lines(*entries: tuple[str, dict | None]) -> None:
    """Write ``.env`` with each name as given. The value is the fixture's field, or empty."""
    lines = [f"{name}={fixture[name.lower()] if fixture else ''}\n" for name, fixture in entries]
    Path(".env").write_text("".join(lines))
    Path(".env").chmod(0o600)


def upper(fixture: dict) -> list[tuple[str, dict]]:
    return [(name.upper(), fixture) for name in fixture]


def lower(fixture: dict) -> list[tuple[str, dict]]:
    return [(name, fixture) for name in fixture]


class TestVariableNameCase:
    """A name that is not upper case still counts today, and gives the notice.

    A later release reads only ORG_ID, CLIENT_ID, SECRET and SCOPES. The notice comes
    when that release would give a different result.
    """

    @pytest.mark.skipif("sys.platform == 'win32'", reason="Windows names have no case")
    def test_a_lower_case_environment_variable_still_counts_and_gives_the_notice(
        self, monkeypatch, caplog
    ) -> None:
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "secret"})
        monkeypatch.setenv("secret", A["secret"])
        settings, report = load_config_with_report()
        assert credential(settings) == A
        lines = notice_lines(caplog)
        assert len(lines) == 1
        assert "'secret'" in lines[0] and "environment" in lines[0]
        assert A["secret"] not in caplog.text
        assert [notice["code"] for notice in report.notices] == ["variable_name_case"]

    def test_a_later_lower_case_line_in_dotenv_still_wins_and_gives_the_notice(
        self, caplog
    ) -> None:
        write_dotenv_lines(*upper(A), ("secret", B))
        settings, report = load_config_with_report()
        assert credential(settings) == {**A, "secret": B["secret"]}
        lines = notice_lines(caplog)
        assert len(lines) == 1 and "'secret'" in lines[0] and ".env" in lines[0]
        assert B["secret"] not in caplog.text and A["secret"] not in caplog.text

    def test_an_empty_lower_case_line_in_dotenv_gives_the_notice(self, caplog) -> None:
        write_dotenv_lines(*upper(A), ("secret", None))
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.code == "partial_source"  # as today
        assert len(notice_lines(caplog)) == 1
        assert [n["code"] for n in info.value.report.notices] == ["variable_name_case"]

    def test_an_upper_case_line_after_a_lower_case_one_gives_no_notice(self, caplog) -> None:
        write_dotenv_lines(("secret", B), *upper(A))
        settings, report = load_config_with_report()
        assert credential(settings) == A
        assert notice_lines(caplog) == [] and report.notices == []

    def test_the_same_value_in_both_cases_gives_no_notice(self, caplog) -> None:
        write_dotenv_lines(*upper(A), ("secret", A))
        assert load_config_with_report()[1].notices == []
        assert notice_lines(caplog) == []

    def test_a_higher_source_gives_no_notice(self, caplog) -> None:
        write_profile("prod", A)
        write_dotenv_lines(*lower(B))
        settings, report = load_config_with_report(profile="prod")
        assert credential(settings) == A
        assert report.notices == [] and notice_lines(caplog) == []

    def test_a_lower_source_that_holds_the_credential_gives_the_notice(
        self, tmp_path, caplog
    ) -> None:
        """Today .env wins. The later release skips .env and uses the default config."""
        write_config(tmp_path / "config.yaml", B)
        write_dotenv_lines(*lower(A))
        settings, report = load_config_with_report()
        assert credential(settings) == A
        lines = notice_lines(caplog)
        assert len(lines) == 1
        for name in A:
            assert f"'{name}'" in lines[0]

    def test_the_notice_shows_once_per_run(self, caplog) -> None:
        write_dotenv_lines(*lower(A))
        load_config()
        load_config()
        assert len(notice_lines(caplog)) == 1

    def test_the_config_check_lists_the_notice_and_prints_it_once(self, caplog) -> None:
        write_dotenv_lines(*upper(A), ("Secret", B))
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 0, result.output
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert [notice["code"] for notice in document["notices"]] == ["variable_name_case"]
        assert "'Secret'" in document["notices"][0]["message"]
        # The log record stays for the TUI. The CLI prints it as one Notice line on stderr.
        assert len(notice_lines(caplog)) == 1
        assert len(notice_stderr_lines(result.stderr)) == 1
        assert B["secret"] not in result.output

    def test_the_tui_shows_the_notice_once(self, caplog) -> None:
        write_dotenv_lines(*lower(A))
        with (
            patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app,
            patch.object(cli, "exit_without_waiting_for_workers"),
        ):
            make_app.return_value.return_code = 0
            cli.run_tui(None)
        kept = make_app.call_args.kwargs["startup_warnings"]
        # It shows as a toast when the app is ready, as the other warnings do.
        assert len([text for text, _ in kept if "[variable_name_case]" in text]) == 1
        state = AppState(settings=make_app.call_args.kwargs["settings"])
        state.reload_settings()
        state.reload_settings()
        # The run already showed it, so a reload does not show it again.
        assert len(notice_lines(caplog)) == 1


@pytest.mark.skipif("sys.platform == 'win32'")
def test_the_readable_file_warning_shows_once_per_run_in_the_tui(tmp_path, caplog) -> None:
    """A reload in the TUI reads the file again. The warning is not shown again."""
    config = tmp_path / "config.yaml"
    config.write_text("monitor_interval: 30\n")
    config.chmod(0o644)
    with (
        patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app,
        patch.object(cli, "exit_without_waiting_for_workers"),
    ):
        make_app.return_value.return_code = 0
        cli.run_tui(None)
    state = AppState(settings=make_app.call_args.kwargs["settings"])
    state.reload_settings()
    state.reload_settings()
    readable = [r for r in caplog.records if "readable by other users" in r.getMessage()]
    assert len(readable) == 1


class TestConfigCheckWithAnInvalidSetting:
    def test_json_reports_the_invalid_value_as_a_problem(self, monkeypatch) -> None:
        set_env(monkeypatch, A)
        monkeypatch.setenv("MONITOR_INTERVAL", "not-a-number")
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 1  # as before
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document["ok"] is False
        assert [p["code"] for p in document["problems"]] == ["invalid_setting"]
        assert "monitor_interval" in document["problems"][0]["message"]
        assert "not-a-number" not in result.output
        assert [s["kind"] for s in document["sources"] if s["used"]] == ["environment"]

    def test_json_reports_a_dotenv_that_cannot_be_read(self) -> None:
        Path(".env").write_bytes(b"SECRET=\xff\xfe\n")
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert [p["code"] for p in document["problems"]] == ["dotenv_unreadable"]

    def test_text_still_prints_one_configuration_error_line(self, monkeypatch) -> None:
        monkeypatch.setenv("MONITOR_INTERVAL", "not-a-number")
        result = CliRunner().invoke(main, ["cli", "config"])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr.startswith("Configuration error: environment or .env:")


class TestConfigCheckWithAFieldThatIsNotText:
    """A credential field in a file that is not text, e.g. a number or a list."""

    @pytest.mark.parametrize(
        ("field", "value"),
        [("client_id", 123456789), ("org_id", 123), ("scopes", ["openid", "AdobeID"])],
    )
    def test_json_is_valid_and_shows_no_value_that_is_not_text(
        self, tmp_path, field: str, value
    ) -> None:
        path = tmp_path / "creds.yaml"
        path.write_text(yaml.safe_dump({**A, field: value}))
        path.chmod(0o600)
        result = CliRunner().invoke(main, ["-c", str(path), "cli", "config", "-F", "json"])
        assert result.exit_code == 1, result.output
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert [p["code"] for p in document["problems"]] == ["invalid_setting"]
        assert document["credential"][field] is None
        assert str(value) not in result.stdout.replace(f'"{field}"', "")

    def test_a_profile_gives_the_same_json(self) -> None:
        write_profile("prod", {**A, "client_id": 123456789})
        result = CliRunner().invoke(main, ["--profile", "prod", "cli", "config", "-F", "json"])
        assert result.exit_code == 1
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        assert document["credential"]["client_id"] is None

    def test_text_still_prints_one_configuration_error_line(self, tmp_path) -> None:
        path = tmp_path / "creds.yaml"
        path.write_text(yaml.safe_dump({**A, "client_id": 123456789}))
        path.chmod(0o600)
        result = CliRunner().invoke(main, ["-c", str(path), "cli", "config"])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr.startswith("Configuration error: ")
        assert "client_id" in result.stderr


class TestTheNoticeNamesOnlyTheNamesThatChangeTheResult:
    @pytest.mark.skipif("sys.platform == 'win32'", reason="Windows names have no case")
    def test_a_partial_environment_names_only_its_own_name(self, monkeypatch, caplog) -> None:
        """Today the partial environment stops the lookup, so .env is not used."""
        monkeypatch.setenv("secret", A["secret"])
        write_dotenv_lines(*lower(B))
        with pytest.raises(CredentialError) as info:
            load_config()
        assert info.value.code == "partial_source"  # as today
        lines = notice_lines(caplog)
        assert len(lines) == 1
        assert "'secret' in environment variables" in lines[0]
        assert ".env" not in lines[0]

    @pytest.mark.skipif("sys.platform == 'win32'", reason="Windows names have no case")
    def test_an_empty_name_that_another_name_replaces_is_not_named(
        self, monkeypatch, caplog
    ) -> None:
        set_env(monkeypatch, {k: v for k, v in A.items() if k != "secret"})
        monkeypatch.setenv("Secret", "")
        monkeypatch.setenv("secret", A["secret"])
        settings = load_config()
        assert credential(settings) == A  # as today
        lines = notice_lines(caplog)
        assert len(lines) == 1
        assert "'secret'" in lines[0] and "'Secret'" not in lines[0]

    def test_an_empty_line_in_dotenv_before_the_one_that_counts_is_not_named(self, caplog) -> None:
        write_dotenv_lines(*upper(A)[:2], ("Secret", None), ("secret", B), upper(A)[3])
        settings = load_config()
        assert settings.secret.get_secret_value() == B["secret"]  # as today
        lines = notice_lines(caplog)
        assert len(lines) == 1
        assert "'secret' in .env file" in lines[0] and "'Secret'" not in lines[0]

    def test_an_empty_line_in_dotenv_that_takes_a_field_away_is_named(self, caplog) -> None:
        write_dotenv_lines(*upper(A), ("secret", None))
        with pytest.raises(CredentialError):
            load_config()
        lines = notice_lines(caplog)
        assert len(lines) == 1 and "'secret' in .env file" in lines[0]

    def test_an_empty_line_that_a_later_name_replaces_gives_no_notice(self, caplog) -> None:
        """``secret=`` then ``Secret=``: no field either way, so the result is the same."""
        write_dotenv_lines(*upper(A)[:2], ("secret", None), ("Secret", None), upper(A)[3])
        with pytest.raises(CredentialError):
            load_config()
        assert notice_lines(caplog) == []


CODES = json.loads((Path(__file__).parent / "standard_cases" / "codes-v1.json").read_text())
ERROR_LINE = re.compile(r"Error \[([a-z_]+)\]: (\S.*)")


def error_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("Error [")]


def _missing_profile(tmp_path, monkeypatch) -> list[str]:
    return ["--profile", "missing", "cli", "list"]


def _bad_profile_name(tmp_path, monkeypatch) -> list[str]:
    return ["--profile", "bad\x1b[31mname\x07", "cli", "list"]


def _profile_and_config(tmp_path, monkeypatch) -> list[str]:
    write_profile("prod", A)
    return ["--profile", "prod", "-c", str(write_config(tmp_path / "c.json", B)), "cli", "list"]


def _partial_environment(tmp_path, monkeypatch) -> list[str]:
    set_env(monkeypatch, {k: v for k, v in A.items() if k != "scopes"})
    return ["cli", "list"]


def _missing_config_file(tmp_path, monkeypatch) -> list[str]:
    return ["-c", str(tmp_path / "missing\x1b]0;title\x07\n.yaml"), "cli", "list"]


def _broken_profile(tmp_path, monkeypatch) -> list[str]:
    write_profile("prod", '{"secret": "' + A["secret"] + '", ')
    return ["--profile", "prod", "cli", "list"]


def _no_credential(tmp_path, monkeypatch) -> list[str]:
    return ["cli", "list"]


def _no_credential_verify(tmp_path, monkeypatch) -> list[str]:
    return ["cli", "verify", "-F", "json"]


def _no_credential_config(tmp_path, monkeypatch) -> list[str]:
    return ["cli", "config"]


def _partial_config_json(tmp_path, monkeypatch) -> list[str]:
    set_env(monkeypatch, {k: v for k, v in A.items() if k != "org_id"})
    return ["cli", "config", "-F", "json"]


def _no_credential_config_json(tmp_path, monkeypatch) -> list[str]:
    return ["cli", "config", "-F", "json"]


def _tui_missing_profile(tmp_path, monkeypatch) -> list[str]:
    return ["--profile", "missing"]


ERROR_CASES = [
    (_missing_profile, "profile_not_found"),
    (_bad_profile_name, "invalid_profile_name"),
    (_profile_and_config, "profile_and_config_both_given"),
    (_partial_environment, "partial_source"),
    (_missing_config_file, "file_unreadable"),
    (_broken_profile, "file_unreadable"),
    (_no_credential, "no_credential"),
    (_no_credential_verify, "no_credential"),
    (_no_credential_config, "no_credential"),
    (_partial_config_json, "partial_source"),
    (_no_credential_config_json, "no_credential"),
    (_tui_missing_profile, "profile_not_found"),
]


class TestErrorLine:
    """A lookup error that stops the run is one line ``Error [code]: message`` on stderr.

    The form is the advice in "Lines on stderr" of the credentials standard. A tool that
    runs this one as a child process and hides its stderr looks for lines with this start.
    """

    @pytest.mark.parametrize(
        ("setup", "code"), ERROR_CASES, ids=[f"{s.__name__[1:]}" for s, _ in ERROR_CASES]
    )
    def test_one_line_with_the_code(self, setup, code, tmp_path, monkeypatch) -> None:
        args = setup(tmp_path, monkeypatch)
        with patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app:
            # Narrow, so a line that wraps would show as two lines.
            result = CliRunner().invoke(main, args, env={"COLUMNS": "40"})
        make_app.assert_not_called()
        assert result.exit_code == 1  # as before
        lines = error_lines(result.stderr)
        assert len(lines) == 1, result.stderr
        assert result.stderr == lines[0] + "\n"  # nothing else, and not wrapped
        match = ERROR_LINE.fullmatch(lines[0])
        assert match is not None, lines[0]
        assert match.group(1) == code
        assert code in CODES["errors"]
        assert "Configuration error" not in result.stderr
        assert "Authentication error" not in result.stderr
        assert all(ch.isprintable() for ch in lines[0]), repr(lines[0])
        for secret in (A["secret"], B["secret"]):
            assert secret not in result.output
            assert "fake-secret" not in lines[0]

    @pytest.mark.parametrize("setup", [_partial_config_json, _no_credential_config_json])
    def test_json_on_stdout_is_unchanged(self, setup, tmp_path, monkeypatch) -> None:
        result = CliRunner().invoke(main, setup(tmp_path, monkeypatch))
        document = json.loads(result.stdout)
        assert_shape(document, "config-check-v1")
        (problem,) = document["problems"]
        (line,) = error_lines(result.stderr)
        assert line == f"Error [{problem['code']}]: {problem['message']}"

    def test_the_message_is_the_one_the_config_check_gives(self) -> None:
        result = CliRunner().invoke(main, ["cli", "list"])
        assert error_lines(result.stderr) == [f"Error [no_credential]: {NO_CREDENTIAL}"]

    def test_a_setting_that_is_not_valid_keeps_its_own_line(self, monkeypatch) -> None:
        """invalid_setting is a code of this tool, not of the standard: no error line."""
        set_env(monkeypatch, A)
        monkeypatch.setenv("MONITOR_INTERVAL", "abc")
        result = CliRunner().invoke(main, ["cli", "list"])
        assert result.exit_code == 1
        assert error_lines(result.stderr) == []
        assert result.stderr.startswith("Configuration error: ")

    def test_the_tui_keeps_its_own_line_for_a_setting_that_is_not_valid(self, monkeypatch) -> None:
        set_env(monkeypatch, A)
        monkeypatch.setenv("MONITOR_INTERVAL", "abc")
        with patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app:
            result = CliRunner().invoke(main, [])
        assert result.exit_code == 1
        make_app.assert_not_called()
        assert error_lines(result.stderr) == []
        assert result.stderr.startswith("Configuration error: ")

    def test_once_per_run(self, capsys) -> None:
        error = CredentialError("profile_not_found", "profile 'x' was not found")
        cli.print_error_line(error.code, str(error))
        cli.print_error_line(error.code, str(error))
        assert error_lines(capsys.readouterr().err) == [
            "Error [profile_not_found]: profile 'x' was not found"
        ]


NOTICE_LINE = re.compile(r"Notice \[([a-z_]+)\]: (\S.*)")


def notice_stderr_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "Notice [" in line]


def _notice_run_env(tmp_path) -> dict[str, str]:
    """A child process with a temporary home and no credential but the ``.env`` here."""
    import os

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k.upper() not in {"COLUMNS", "LINES"}}
    env.update({"HOME": str(home), "USERPROFILE": str(home), "COLUMNS": "40"})
    env.update({"PYTHONUNBUFFERED": "1", "NO_COLOR": "1"})
    return env


class TestNoticeLine:
    """A notice is one line ``Notice [code]: message`` on stderr, with nothing in front.

    The form is the advice in "Lines on stderr" of the credentials standard. The TUI
    still gets the notice from the log record, and shows it once as a toast.
    """

    def _expected(self, stderr: str) -> str:
        (line,) = notice_stderr_lines(stderr)
        match = NOTICE_LINE.fullmatch(line)
        assert match is not None, repr(line)
        assert match.group(1) == "variable_name_case"
        assert match.group(1) in CODES["notices"]
        assert all(ch.isprintable() for ch in line), repr(line)
        return line

    @pytest.mark.parametrize("fmt", ["table", "json"])
    def test_one_line_with_nothing_in_front_and_no_wrap(self, fmt) -> None:
        write_dotenv_lines(*lower(A))
        result = CliRunner().invoke(main, ["cli", "config", "-F", fmt], env={"COLUMNS": "40"})
        assert result.exit_code == 0, result.output
        line = self._expected(result.stderr)
        assert result.stderr == line + "\n"  # nothing else, and not wrapped at 40 columns
        assert len(line) > 40
        for secret in (A["secret"], "fake-secret"):
            assert secret not in result.stderr

    def test_the_line_has_the_message_of_the_config_check(self) -> None:
        write_dotenv_lines(*upper(A), ("Secret", B))
        result = CliRunner().invoke(main, ["cli", "config", "-F", "json"])
        (notice,) = json.loads(result.stdout)["notices"]
        assert notice_stderr_lines(result.stderr) == [
            f"Notice [{notice['code']}]: {notice['message']}"
        ]
        assert B["secret"] not in result.output

    def test_a_notice_before_an_error_gives_two_clean_lines(self) -> None:
        write_dotenv_lines(*upper(A), ("secret", None))
        result = CliRunner().invoke(main, ["cli", "list"], env={"COLUMNS": "40"})
        assert result.exit_code == 1  # as before
        lines = result.stderr.splitlines()
        assert len(lines) == 2, result.stderr
        assert NOTICE_LINE.fullmatch(lines[0])
        assert ERROR_LINE.fullmatch(lines[1])
        assert lines[1].startswith("Error [partial_source]: ")

    def test_quiet_prints_the_notice_as_before(self) -> None:
        write_dotenv_lines(*lower(A))
        client = MagicMock()
        client.__enter__ = MagicMock(return_value=client)
        client.__exit__ = MagicMock(return_value=False)
        client.get_all_logs.return_value = []
        with patch("cja_audit_log_monitor.cli.AuditLogsClient", return_value=client):
            result = CliRunner().invoke(main, ["cli", "query", "-q"])
        assert result.exit_code == 0, result.output
        self._expected(result.stderr)

    def test_once_per_run(self) -> None:
        write_dotenv_lines(*lower(A))
        result = CliRunner().invoke(main, ["cli", "config"])
        self._expected(result.stderr)
        again = CliRunner().invoke(main, ["cli", "config"])
        self._expected(again.stderr)  # a new run shows it again, once

    def test_the_log_record_stays_for_the_tui(self, caplog) -> None:
        write_dotenv_lines(*lower(A))
        load_config()
        load_config()
        (line,) = notice_lines(caplog)
        assert NOTICE_LINE.fullmatch(line)

    def test_the_tui_gets_the_notice_once_and_stderr_gets_the_clean_line(self) -> None:
        write_dotenv_lines(*lower(A))
        with (
            patch("cja_audit_log_monitor.tui.CJAAuditApp") as make_app,
            patch.object(cli, "exit_without_waiting_for_workers"),
        ):
            make_app.return_value.return_code = 0
            result = CliRunner().invoke(main, [], env={"COLUMNS": "40"})
        assert result.exit_code == 0, result.output
        line = self._expected(result.stderr)
        assert result.stderr == line + "\n"
        kept = make_app.call_args.kwargs["startup_warnings"]
        # The toast has the same text as the line, as before.
        assert [text for text, _ in kept if "Notice [" in text] == [line]

    def test_a_live_tui_shows_a_new_notice_once(self) -> None:
        from cja_audit_log_monitor.tui import log_toasts

        app = MagicMock()
        handler = log_toasts.install(app)
        handler.ready = True  # as flush_pending leaves it, on this thread
        try:
            write_dotenv_lines(*lower(A))
            load_config()
            load_config()
        finally:
            log_toasts.uninstall(handler)
        texts = [c.args[0] for c in app.notify.call_args_list if "Notice [" in c.args[0]]
        assert len(texts) == 1
        assert NOTICE_LINE.fullmatch(texts[0])

    @pytest.mark.parametrize("args", [["cli", "config"], ["cli", "config", "-F", "json"]])
    def test_a_real_process_prints_only_the_clean_line(self, tmp_path, args) -> None:
        """In a real process, logging is set up and Rich's log handler is on stderr."""
        import subprocess

        from .fakeapi import command

        work = tmp_path / "work"
        work.mkdir()
        dotenv = work / ".env"
        dotenv.write_text("".join(f"{name}={value}\n" for name, value in A.items()))
        dotenv.chmod(0o600)
        result = subprocess.run(
            [*command(), *args],
            env=_notice_run_env(tmp_path),
            cwd=work,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        line = self._expected(result.stderr)
        assert result.stderr == line + "\n"  # no WARNING in front, not wrapped
        assert "WARNING" not in result.stderr
        assert A["secret"] not in result.stderr + result.stdout

    def test_rich_log_handler_leaves_out_a_notice_and_keeps_a_warning(self, caplog) -> None:
        write_dotenv_lines(*lower(A))
        load_config()
        (notice,) = [r for r in caplog.records if "Notice [" in r.getMessage()]
        warning = logging.LogRecord("cja_audit_log_monitor", logging.WARNING, "", 0, "x", (), None)
        assert cli._not_a_notice(notice) is False
        assert cli._not_a_notice(warning) is True
