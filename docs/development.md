# Development

## Setup

```bash
# Install with dev dependencies
uv sync
```

This installs `pytest`, `pytest-asyncio`, `pytest-httpx`, `pytest-cov`, `pytest-xdist`, `pytest-timeout`, `hypothesis`, `ruff`, and `markdown-it-py` for the README link check alongside the runtime dependencies.

## Tests

```bash
# Whole suite
uv run pytest

# A single file
uv run pytest tests/test_client.py

# A single test
uv run pytest tests/test_client.py::TestAuditLogsClient::test_get_logs

# With coverage (fails below 100%)
uv run pytest --cov

# Faster: spread the tests over every core with pytest-xdist
uv run pytest -n auto --cov

# A longer search in the property tests (5,000 examples each)
uv run pytest tests/test_properties.py --hypothesis-profile=deep
```

`tests/test_properties.py` uses Hypothesis to feed hostile text (control characters, lone surrogates, CJK, emoji and combining marks) to the date parser, the text cleaners, the CSV and TSV writers, the URL redactor and the export path check.

CI measures branch coverage on each Python version and fails below the `fail_under` value in `pyproject.toml`. If you raise coverage, raise that value and the README badge to match.

Tests use `pytest-httpx` to mock HTTP calls. When testing the client, mock both the IMS token endpoint and the CJA API endpoint. CLI tests use Click's `CliRunner` and must prefix subgroup commands with `["cli", ...]`.

## Linting and formatting

```bash
# Check
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts

# Fix
uv run ruff check src tests scripts --fix
uv run ruff format src tests scripts
```

Ruff checks lines up to 100 characters and targets Python 3.11. It uses the rule sets `E`, `F`, `I`, `N`, `W` and `UP`.

## CI on your machine

```bash
# Quick check before you push: ruff and the tests with coverage on Python 3.11 (about 2 minutes)
scripts/ci.sh --quick

# Every CI stage, all at the same time (about 10 minutes)
scripts/ci.sh

# Every stage, with only some Python versions
scripts/ci.sh 3.11 3.14
```

The full run starts these stages at the same time, as `.github/workflows/ci.yml` does:
- lint and tests on each Python version, each in its own environment under `.ci/`
- the floors stage, which installs the lowest versions of the direct dependencies that `pyproject.toml` allows and runs the tests on Python 3.11
- the newest stage, which installs the newest versions of the dependencies and runs the tests on Python 3.14
- a check that the version files agree, a build of the sdist and wheel, a check of the README links inside them, then a test install of the wheel, which runs `cja-audit-log-monitor --help`

Each version stage runs `ruff check`, `ruff format --check` and the tests. The tests run in parallel with pytest-xdist: one worker per core in the quick check and on GitHub, and 2 workers per stage in the full run, where six stages share the machine. Each stage writes its output to `.ci/logs/<stage>.log` and has its own temp folder and coverage file, so the stages do not share files. The script prints one line per stage, the end of the log of any stage that failed, and `All checks passed.` when every stage passed. `uv.lock` is tracked in the repository, so `uv sync` installs the same versions on every machine. Your normal `.venv` is not changed. uv downloads any Python version you do not have.

GitHub runs every stage on every pull request and every push to `main`, and you can start them by hand from the Actions tab. That makes GitHub the real gate, and `--quick` is enough before you push.

## Before you open a pull request

- Write a test that fails without your change, and check that it passes with it.
- Run `scripts/ci.sh --quick`. It must print `All checks passed.`
- Add a changelog entry as a file in `changes/`, not in `CHANGELOG.md`. See `changes/README.md`. Each pull request has its own file, so open pull requests do not conflict over the changelog.
- If you change how the TUI looks, regenerate the screenshots (see below) and look at them.
- Never put credentials, org IDs, real names or emails in code, tests, screenshots or commit messages. Test data uses example.com.

## Releases

1. Set the new version in `pyproject.toml` and in `known-differences.json`, run `uv lock` so that `uv.lock` has it too, and run `python scripts/changelog.py release <version>`. It writes a dated section to `CHANGELOG.md` from the Unreleased entries and the files in `changes/`, then deletes those files.
2. Merge that change to `main`.
3. The owner gives the go for the exact merge commit.
4. Make a signed, annotated tag that matches the version on that merge commit, and push it, e.g. `git tag -s v0.2.0 <merge commit> -m "Release v0.2.0" && git push origin v0.2.0`.

The tag push is the release decision. It publishes to PyPI with no further approval, so push the tag only after the go.

The owner pushes the tag. An agent may carry out these release steps, the tag push included, only when the owner asks for that version in the same session. An unattended run, such as a scheduled job, never publishes.

Two tag rulesets of the repository guard the tags. "Protect release tags" forbids deleting, force pushing and updating a `v*` tag, and has no bypass. "Restrict release tag creation to owner" lets only the owner's account create a `v*` tag. A tag of the form `v*.*.*` starts `.github/workflows/release.yml`, which does these things in order:

- It runs the CI jobs of `ci.yml` on the tagged commit: ruff and the tests on each Python version, the lowest and the newest dependencies, and a build. It stops when the repository is private, because `ci.yml` then skips its jobs.
- It checks that the tag is `v` plus the version in `pyproject.toml`.
- It runs `scripts/check_version_sync.py`, which checks that `known-differences.json` (`tool_version`) and `uv.lock` (the project's own package) state the version of `pyproject.toml`. It names each file that differs with both values. `scripts/ci.sh` and `ci.yml` run it too, so a pull request finds a mismatch.
- It checks that the tag is a signed, annotated tag on the tagged commit whose signature GitHub has verified. A lightweight tag or an unsigned tag stops the release.
- It checks that the tagged commit is on `main`, and that `CHANGELOG.md` has a section for the version.
- The `build` job installs only the `build` group of `uv.lock` (`hatchling>=1.27`), with `uv sync --locked --only-group build --no-install-project`. It installs no development package and does not use the `setup-uv` cache. It builds the wheel and the sdist once into `dist/packages` with `uv build --no-build-isolation`. Right after the build it deletes the `.gitignore` that `uv build` writes there, and writes a `SHA256SUMS` file with their checksums to `dist/`, and gives the hash of that file as the output `sums_sha256`. Nothing else runs after the build. The `dist` artifact is the one folder `dist/`, so the file travels with the built files.
- The `check-dist` job gets the files, checks that `SHA256SUMS` is the file that `build` wrote (its hash is the output `sums_sha256`), checks the files against it and that `dist/packages` holds no other file, then runs `scripts/check_pypi_readme_links.py` on the wheel and the sdist. PyPI shows the README from the package metadata, where a relative link or a relative image is broken, so every link and image target must be an anchor in the page or an absolute `https`, `http` or `mailto` URL. The check reads the Markdown with a CommonMark parser (`markdown-it-py`, in the `readme` group), so code and escaped brackets are not taken for links. It reads only the built files and makes no network call. `scripts/ci.sh` and `ci.yml` run it on every pull request too. This is the only dependency group the job installs. The job then installs the wheel into a new environment and checks `--version` and `--help`, which make no call to Adobe. The install takes packages from PyPI, which is why it runs apart from the build.
- It checks that `SHA256SUMS` is the file that the `build` job wrote (its hash is the output `sums_sha256`), checks the downloaded files against it with `sha256sum -c`, and checks that `dist/packages` holds no other file, hidden or not. Only then does the `publish` job upload the files in `dist/packages` to PyPI through trusted publishing, with no stored token. `SHA256SUMS` is in `dist/`, so it is not uploaded to PyPI. The upload job uses the `pypi` environment, which has no required reviewer. It runs only when every job before it, including `check-dist`, passed.
- It creates the GitHub release with the same files and the same `SHA256SUMS` that the build wrote.
- It checks that PyPI and the GitHub release hold the built files, that the `SHA256SUMS` of the release is the one the build wrote, and that PyPI has a publish attestation for each file. It tries again while PyPI does not list a built file yet. It fails at once when PyPI lists a file with another digest or a file that was not built.

`tests/test_release_workflow.py` checks these steps in the workflow file.

### When a job fails after the upload

Once the `publish` job has passed, the version is on PyPI, and PyPI never takes the same file name twice. Do not use **Re-run all jobs** then. It would build the package again and run `publish` again, and that upload fails because the files are already there. The new sdist would also have other digests than the published one.

Use **Re-run failed jobs** in the Actions tab instead. It runs only the jobs that failed and the jobs after them, with the files and the `SHA256SUMS` that the first `build` job made.

- If `github-release` failed before it created the release, a rerun of the failed jobs creates the release and then runs `verify`.
- If `github-release` failed after it created the release, its rerun fails, because the release exists. Then compare the assets of the release with the `dist` artifact of the run, which holds the built files and `SHA256SUMS`. Add any missing file from that artifact with `gh release upload v<version> <file>`. Do not write a new `SHA256SUMS`, because `verify` compares the one on the release with the one in the artifact. Then run the commands of the `verify` job by hand.
- If only `verify` failed, a rerun of the failed jobs runs `verify` again. Read its log first. `verify` fails at once on a wrong digest or on a file that was not built. That is a real fault, and a rerun does not fix it. A rerun helps only when PyPI or GitHub was slow and a file was not there yet.
- If `publish` failed after PyPI took one of the two files, stop and look at PyPI before you do anything else.

No release of this repository has needed this recovery yet, so none of these steps has been used in a real release.

## Project layout

The package lives in `src/cja_audit_log_monitor/`. Core modules: `cli.py`, `auth.py`, `client.py`, `config.py`, `credentials.py`, `models.py`, `alerts.py`, `monitor.py`, `notifications.py`, `formatters.py`, `stats.py`, `export.py`, `utils.py`. The TUI lives under `src/cja_audit_log_monitor/tui/` (app, state, styles, screens, widgets, modals).

Each TUI view (`tui/screens/*.py`) subclasses `ContentView`, a plain widget that the app mounts once, on first visit, into a `ContentSwitcher`. Views are not Textual `Screen` objects. A `Screen` mounted as a child gets no space on the screen and shows nothing.

## The Adobe credentials standard

The tool follows version 1 of the Adobe credentials standard, which the Adobe tooling repos share. The standard says how a tool finds, checks, shows and protects the credential. `src/cja_audit_log_monitor/credentials.py` holds the lookup.

- `tests/standard_cases/` holds a copy of the shared cases, the JSON shapes and the codes. `SOURCE.json` there records the commit they came from and a checksum for each file. Do not edit the copies. Copy them again with the `sync_cases.py` script of the standard.
- `tests/test_standard_cases.py` runs every case against the tool. It skips a case with `until_rule` when the tool meets that Level 3 rule, because such a case tests a notice that only a tool without the rule prints. The tool meets every Level 3 rule that `known-differences.json` does not list.
- `known-differences.json` lists the cases the tool does not pass, each with the reason. A listed case must fail and every other case must pass, so the list can only get shorter.

## Screenshots

The images in `docs/screenshots/` come from the real app, run headless with only the API client mocked:

```bash
uv run python scripts/capture_screenshots.py                                 # 140x42, into docs/screenshots
uv run python scripts/capture_screenshots.py --size 100x30 --out /tmp/shots  # check a narrow terminal
```

The slideshow at the top of the README, `docs/showcase.gif`, uses the same synthetic data. The script drives the app through seven views, saves a screenshot of each, and joins them into a GIF. It also saves the first slide as `docs/showcase.png`. You need Google Chrome and FFmpeg:

```bash
uv run python scripts/make_showcase.py   # writes docs/showcase.gif and docs/showcase.png
```
