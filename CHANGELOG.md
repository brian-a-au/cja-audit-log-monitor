# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.8] - 2026-12-09

### Added

- Dependabot now checks the Python packages in `uv.lock` and the GitHub Actions once a week, and opens a pull request for each update. A new `dependency-review` workflow fails a pull request that adds a dependency with a known vulnerability of moderate severity or higher.
- The release workflow has two more checks before the upload. `scripts/check_version_sync.py` checks that `known-differences.json` and `uv.lock` state the version of `pyproject.toml`, and names each file that differs with both values. `scripts/check_pypi_readme_links.py` checks that the README inside the built wheel and sdist has no relative link and no relative image, because those are broken on PyPI. Every target must be an anchor in the page or an absolute `https`, `http` or `mailto` URL. It reads the Markdown with a CommonMark parser, `markdown-it-py`, which is in the `dev` and `readme` dependency groups, and makes no network call. `scripts/ci.sh` and the CI workflow run both checks on every pull request too. The README has no relative link today, so it did not change. Nothing in the tool changes.

### Changed

- An error that stops the credential lookup is now one line on stderr in the form `Error [code]: message`, e.g. `Error [partial_source]: environment variables: only some of the four credential fields are set. Missing: SCOPES. One source must give all four.` Before, the line started with `Configuration error:`, and with no credential at all most commands printed `Authentication error: OAuth not configured.` The code is one of the error codes of the Adobe credentials standard: `no_credential`, `partial_source`, `profile_not_found`, `file_unreadable`, `invalid_profile_name` or `profile_and_config_both_given`. The line shows once per run. `cli config -F json` also prints it on stderr, and the JSON on stdout does not change. The message never shows the secret. A setting that is not valid still gives a `Configuration error:` line, because its code belongs to this tool. The exit codes do not change, and the tool uses the same credential as before. This is the form that the standard advises in its section "Lines on stderr", so a tool that runs this one as a child process can show why the lookup failed.
- Dependabot no longer proposes `httpx` 0.29 or later. `pytest-httpx` accepts only `httpx` 0.28, so that update could not resolve and failed the weekly Dependabot run. Patch releases of `httpx` 0.28 still come. A test says when to remove this rule, once the locked `pytest-httpx` accepts `httpx` 0.29.
- Dependabot now merges the weekly minor and patch updates of `ruff`, `pytest`, `pytest-cov`, `pytest-xdist` and `hypothesis` with no person, after every required check passes and a review script confirms the lockfile change. The owner merges every other update. The development tools are now a dependency group in `pyproject.toml`, so `uv sync` installs them and `--extra dev` is no longer needed.
- A credential notice is now one line on stderr in the form `Notice [code]: message`, e.g. `Notice [variable_name_case]: These variable names are not in upper case and set a credential field: 'secret' in .env file. ...`. Before, the log handler printed it as a warning, with `WARNING` in front, and wrapped a long notice over several lines at the width of the terminal. The line now has nothing in front and does not wrap, so a tool that runs this one as a child process can find it. This is the form that the Adobe credentials standard advises in its section "Lines on stderr". The notice still shows once per run, with the same message, also with `-q`, and the TUI still shows it once as a toast. Warnings, exit codes, stdout and the JSON output do not change.
- The release workflow now builds the package in a job that installs no development package. The `build` job installs only the new `build` group of `uv.lock` (`hatchling>=1.27`), runs `uv build --no-build-isolation`, writes `SHA256SUMS` and keeps the files. It does not use the `setup-uv` cache and runs nothing after the build. The README link check and the smoke install of the wheel moved to a new job, `check-dist`, which installs only a small `readme` group. The `publish` job waits for `check-dist`. `publish` and `github-release` check that `SHA256SUMS` is the file that `build` wrote, and that `dist/packages` holds only the files it lists. Nothing in the tool changes.
- The release workflow now builds into `dist/packages`, deletes the `.gitignore` that `uv build` writes there, and writes `SHA256SUMS` to `dist/` in the `build` job right after the build. The artifact is the one folder `dist/`, so the file travels with the built files. The upload job checks the files against it with `sha256sum -c` before the upload, and checks that `dist/packages` holds no other file, so the files on PyPI are the files that were built and tested. `SHA256SUMS` is not uploaded to PyPI. The GitHub release attaches that same file, and `verify` compares the release with it. Before, `SHA256SUMS` was written only after the upload. The check of PyPI in `verify` now waits only while PyPI does not list a built file yet. It fails at once when PyPI lists a file with another digest or a file that was not built. Before, it tried 10 times in both cases. Nothing in the tool changes.
- The release process is now one rule: a signed `v<version>` tag on the merged release commit publishes to PyPI, with no further approval. `docs/development.md` said that the release waited for the maintainer to approve the `pypi` environment, which it did not. Before the upload, the release workflow now also checks that the tag is a signed, annotated tag on the tagged commit with a signature that GitHub has verified, that the tagged commit is on `main`, that `CHANGELOG.md` has a section for the version, and that the built wheel installs and runs `--version` and `--help`. After the upload, it checks that PyPI and the GitHub release hold the built files and that PyPI has an attestation for each one. Only a tag of the form `v*.*.*` starts it. `docs/development.md` now says what to do when a job fails after the upload. Nothing in the tool changes.

### Security

- The locked versions of four packages that the tool uses through its dependencies now have the fixes for known security issues: `anyio` 4.16.0, `certifi` 2026.11.20, `idna` 3.21 and `pygments` 2.21.0. The installed package does not pin them, so this matters for a checkout that uses `uv.lock`.

## [0.1.7] - 2026-11-30

This release changes no lookup result and no exit code. The tool uses the same credential as 0.1.6.

### Added

- The GitHub release now holds a `SHA256SUMS` file with the checksums of the wheel and the sdist, as the other Adobe tooling releases do.

### Fixed

- In the TUI, the warning that other users can read a credential file came back each time the settings were loaded again. It now shows once per run, in the TUI and in every CLI command.
- `cli init` made only the last folder of the config file path private. A folder above it that `cli init` created had the default mode. Now each folder that `cli init` creates has mode 0700, whatever the umask. A folder that already exists keeps its mode, also when the path passes through it with `..`.
- `cli config -F json` wrote no JSON when a setting had a value that the tool cannot use, e.g. `MONITOR_INTERVAL=abc`, or when `.env` could not be read. It now writes the config check document with one problem, with the code `invalid_setting` or `dotenv_unreadable`. These codes belong to this tool and are not in the standard. The message names the setting and never its value. A credential field that is not text, e.g. `client_id: 123456789` in a config file, is such an invalid setting, and it shows as null in `credential`. The exit code is still 1.

### Changed

- The copy of the Adobe credentials standard in `tests/standard_cases/` now comes from a newer commit. Its codes file lists four new notice codes, among them `variable_name_case`, which this tool prints. Nothing that the tool does or prints changes.

### Deprecated

- The credential variable names in another case than upper case, e.g. `secret`, are deprecated. A later release, planned as 0.2.0, will read only `ORG_ID`, `CLIENT_ID`, `SECRET` and `SCOPES` in the environment and in `.env`. This release still reads the other names and uses the same credential as 0.1.6. When a name that is not in upper case gives a credential field or replaces one, so that the later release would find another credential or none, each command that looks up the credential prints a notice with the code `variable_name_case` once per run on stderr. The notice names those names and never a value. `cli config -F json` lists it under `notices`, and the TUI shows it as a toast. To prepare, write the four names in upper case.
- A correction to the 0.1.6 entry that says the upper case name always wins. That holds for the environment variables only. In `.env`, the tool treats names that differ only in case as one name, and a name in another case can replace the upper case one, e.g. a `secret` line after a `SECRET` line replaces its value. The later release will read only the upper case names there too.

## [0.1.6] - 2026-11-29

This release has breaking changes in how the tool finds the credential and in what `cli config` and `cli verify` print. Each one starts with **Breaking.** under Changed. Read them before you upgrade.

### Added

- Profiles. `--profile NAME` uses the credential in `~/.cja/orgs/NAME/config.json`, a folder that the Customer Journey Analytics tools share. You can also name the profile in the `CJA_PROFILE` environment variable. The tool reads a profile and never writes one. A profile that does not exist is an error, and so is `--profile` together with `-c`. See [Profiles](docs/configuration.md#profiles).
- `cli config` now shows where the credential comes from, whether the secret is set, and the scopes. It also lists each place that holds a credential and was not used. `cli config -F json` writes the same facts in the shape `adobe-credentials/v1/config-check`. The command makes no network call. When the tool finds no usable credential, `cli config -F json` still writes the JSON, lists the problem with its code, e.g. `partial_source` or `profile_not_found`, and exits 1. When a file that the tool reads for the credential cannot be used, the code is `file_unreadable` and the message names the file. This covers a `-c` or `CJA_CONFIG_PATH` file that does not exist. It also covers a config file that is a folder, cannot be read, is not valid YAML or JSON, or does not hold one mapping of settings, and a profile that cannot be read or is not valid JSON. Without `-F json`, `cli config` prints one line that starts with `Configuration error:` instead, and exits 1. Every other command and the TUI do the same.
- `cli verify` now reports sign-in and the log fetch as two separate results. A failed result has a code and says what to do, e.g. `bad_secret`, `scopes_rejected` or `no_product_access`. Adobe's text in each message is cut to 200 characters after any secret is removed. See [Check the credential](docs/cli.md#check-the-credential).
- At sign-in, `cli verify` names the HTTP status in its message, e.g. `HTTP 503: ...`, and then gives Adobe's text. A 429 or 5xx answer at sign-in has the code `sign_in_failed`, and its message says that the cause can be at Adobe, so wait a few minutes and try again. The code is `unreachable` when no answer comes, and when an answer with status 200 holds no token that the tool can read.
- For the log fetch, `cli verify` gives the code `product_check_failed` when the audit log API answers but the answer does not show whether the credential has access. This is a 429 or 5xx answer that is still there after the retries, another 4xx answer, or an answer that the tool cannot read. When no answer comes, the code is `unreachable`. When the audit log API answers 401 and the tool then cannot get a new token, the log fetch fails with `product_check_failed`. It fails with `unreachable` instead when the sign-in service gave no answer, or an answer that did not come from Adobe. In both cases the message starts with `The tool could not sign in again to fetch the logs.`
- The tool now warns when other users can read a profile, or a `.env` file that holds a credential field. It already gave this warning for the config file.
- The docs now say that `-c` accepts a JSON file as well as a YAML file.
- The tool now follows version 1 of the Adobe credentials standard, with Levels 1, 2 and 3. The shared test cases are in `tests/standard_cases/`, and the tool passes each case that applies to it. `known-differences.json` lists the cases that do not apply to this tool, and lists no case that it fails.

### Fixed

- The TUI could freeze for good when a background thread and the main thread logged a warning at the same moment. The background thread held the lock of the handler that shows warnings as toasts, and it waited for the main thread. The main thread waited for that lock. The background thread now passes the toast to the main thread and does not wait.
- The TUI could freeze for good, now and then, when it showed a toast. Textual checks that a notification has not expired and then makes its toast. If the notification expired in between, Textual started the toast's timer with a time below zero, and that timer looped for ever. The TUI now raises a timer time of zero or below to 0.01 seconds, so the toast is removed at once. This also made a CI test stop and never finish.
- A test that runs longer than 150 seconds now prints the stack of every thread, and after 180 seconds it fails. Each CI job also has a time limit. A test that hangs now names itself in the CI log.

### Changed

- **Breaking.** The tool now takes the four credential fields (`org_id`, `client_id`, `secret` and `scopes`) from one place and never mixes two places. Before, it took each field from the highest place that had it, e.g. three fields from the environment and the secret from the config file. To fix a setup that mixed places, put all four fields in one place. `cja-audit-log-monitor cli config` shows which place the tool uses.
- **Breaking.** A place that holds some of the four credential fields and not all of them is now an error that names the missing fields. The tool does not go on to a lower place. To fix it, add the missing fields there, or remove the fields that are set there, e.g. `unset CLIENT_ID`.
- **Breaking.** The tool no longer has built-in scopes. Before, a credential without scopes used `openid,AdobeID,read_organizations,additional_info.projectedProductContext`. A credential without scopes is now an error that names `scopes`. To fix it, copy the scopes from the credential page in the Developer Console into `SCOPES`, or into `scopes` in your profile or config file.
- **Breaking.** A credential in the config file you give with `-c` now wins over the environment variables and `.env`. Before, the environment variables and `.env` won. Remove the credential fields from that file if you want the environment variables to be used. A `-c` file with no credential fields works as before. Every other setting still comes from the environment variables first, then `.env`, then the config file.
- **Breaking.** A credential field with an empty value, e.g. `SECRET=`, now counts as not set. This is the same in the environment variables, `.env`, a profile and the config file. Before, an empty environment variable or `.env` line replaced the value from a lower place with nothing, and the tool then had no credential. Now the tool does not count the empty field, so it can use a credential from a lower place, or report the other fields in that place as a partial credential. If you set an empty value to turn a credential off, remove the credential from the lower place.
- **Breaking.** Scopes that name no scope, e.g. `SCOPES=,`, now count as not set, as an empty value does. Before, the tool counted them as set and sent no scopes to Adobe.
- **Breaking.** A config file path that you name with `-c` or with the `CJA_CONFIG_PATH` environment variable must now exist. A path that does not exist, or is a folder, is a `Configuration error:` that names the path, in the CLI and in the TUI. Before, the tool gave a warning for a missing `-c` file, said nothing for a missing `CJA_CONFIG_PATH` file, and went on with the other places. To fix it, correct the path, create the file with `cja-audit-log-monitor -c PATH cli init`, or remove `-c` or unset `CJA_CONFIG_PATH`. The default config file can still be absent.
- **Breaking.** The tool now reads the `CJA_PROFILE` environment variable. When it is set, the credential comes from that profile, and the profile wins over the environment variables, `.env` and the default config file. Unset `CJA_PROFILE` if you set it for another tool and do not want it here.
- **Breaking.** The TUI no longer opens when the config file cannot be read or holds an invalid setting, or when the credential lookup fails, e.g. when a profile does not exist. Before, it opened with the settings from the environment variables and `.env`, and showed a warning in the header. It now prints one line that starts with `Configuration error:` and names the file, as the CLI does. Fix the file and start the TUI again.
- **Breaking.** `cli verify -F json` has a new shape, `adobe-credentials/v1/live-test`, which the Adobe tooling repos share. The keys `connected`, `authenticated` and `error` are gone. Read `ok`, `sign_in` and `product_access` in their place. `org_id`, `api_url` and `total_logs_available` are kept.
- **Breaking.** `cli config` now exits with 1 when the tool found no credential, in the text format and in JSON. Before, it exited with 0. The exit code is now 0 only when the JSON document says `"ok": true`.
- **Breaking.** A credential field in `.env` that refers to another variable, e.g. `SECRET=${MY_SECRET}`, is no longer filled in from that variable. The tool reads the text as written. To fix it, write the value itself in `.env`, or set `SECRET` in the environment.
- **Breaking.** The environment variable with the upper case name, e.g. `SECRET`, now always wins over a variable with the same name in another case, e.g. `secret`. Before, the one that came later in the environment won, and an empty one could hide the other.
- `cli verify` with no credential now prints `Configuration error: No credential was found.` on stderr and the ways to give one. Before, it printed `Authentication failed: OAuth not configured` on stdout. It still exits 1.
- The client ID is now shown as its first 4 and last 4 characters, e.g. `aaaa****4444`, in `cli config` and in the TUI config view. Before, `cli config` showed the first 8 characters and the TUI showed the first 12. A client ID of 8 characters or fewer shows as `****`.
- The "OAuth not configured" error now lists every way to give a credential.
- An error from the audit log API now shows at most 200 characters of Adobe's text. Before, it showed 300. The tool removes the token and the secret first, and then cuts the text.
- A config file that does not parse now gives `not valid YAML or JSON` in its `Configuration error:` line. Before, the line said `not valid YAML`, also for a JSON file given with `-c`.

### Security

- A sign-in error from Adobe that repeats the client secret no longer shows it. The tool already removed a `client_secret=` pair from the error text. It now also removes the secret itself wherever the answer holds it.
- A sign-in error could still show the end of a client secret that holds `&` or a space. The tool now removes the whole secret first.
- An error from Adobe that repeats the client ID now shows it masked, e.g. `aaaa****4444`. An error from the API that repeats the access token or the client secret no longer shows them.
- A `${NAME}` in a credential field in `.env` is now read as written. Before, the tool replaced it with the value of the environment variable `NAME`, so a secret that holds `${` was changed, and a field could come from the environment when `.env` was the place in use.

## [0.1.5] - 2026-11-26

### Fixed

- The CLI alert panel showed "None" for an entry with no action or component, e.g., `Component: None - None`, and "- UTC" for an entry with no time. It now shows "-", as the log tables do.
- In the TUI, a second refresh of the alerts view while its rules list was still being rebuilt could leave rule cards without their checkboxes until the app was restarted. Rebuilds now run one after another.
- An export or report written with `--force` could leave an empty file in place of the old one after a crash or power loss. The tool now syncs the new file to disk before it replaces the old one.
- In the TUI log browser, pressing reset while the action or component dropdown was set sent two API requests. It now sends one.
- When IMS gave a token a lifetime of 0 seconds or less, the tool fetched a new token before every request. It now keeps such a token for at least a minute. A token that stops working sooner is still replaced when the API answers 401.
- When IMS sent a token with an unreadable `expires_in`, the error said "IMS response had no access_token". It now says the `expires_in` is unreadable.
- In the TUI log browser, when every entry was gone while you were past page 1, the footer showed "page 3 of 1" and the prev button stayed on. It now goes back to page 1.
- In the TUI log browser, the loading indicator went away while the browser fetched the last page after the total shrank. It now stays until that page is shown.
- When the monitor's first poll failed, the next poll that worked read only the last few minutes, so events in between were never shown or alerted on. Both the CLI and the TUI monitor now read from the first attempt. In the TUI, those events are now also counted and alerted on, not shown as context.
- An API response with an unreadable paging field, e.g., `"totalElements": null`, ended a command with "Unexpected error: ValidationError". It now gives the usual API error. An unknown `page` field in a response is now ignored.

## [0.1.4] - 2026-11-25

### Changed

- Changelog entries for unreleased changes now live as one file per pull request in `changes/`, and `scripts/changelog.py release` folds them into `CHANGELOG.md` at release time. Open pull requests no longer conflict over the top of the changelog.
- Tests now run in parallel with pytest-xdist, on GitHub and in `scripts/ci.sh`. `scripts/ci.sh --quick` takes about 1 minute instead of about 7, and the full run about 4 minutes instead of about 8.
- The credential setup steps in the README, `.env.example`, `cli init` and the "OAuth not configured" error now list `SCOPES` with `ORG_ID`, `CLIENT_ID` and `SECRET`. They use a placeholder instead of a scope list that often did not match the credential. The config file that `cli init` writes no longer sets `scopes`.
- `scripts/ci.sh` now starts all its stages at the same time, each with its own log under `.ci/logs/`. `scripts/ci.sh --quick` runs only ruff and the tests with coverage on Python 3.11, which is enough before a push now that GitHub runs every stage.

## [0.1.3] - 2026-11-20

### Fixed

- In the TUI, the monitor's live stream showed only its column headers before monitoring started. It now shows `monitor stopped · press space to start` until the monitor starts, and again after a stop that left the stream empty.
- In the TUI, closing the export dialog while it fetched all matching entries cancelled the export without a word. A toast now says `export cancelled`. A write that has already started still finishes and is reported as before.
- A webhook or Slack endpoint that sent its reply headers one byte at a time could still stall a poll, because the timeout applies to each read. Each send now has an overall deadline: the webhook's `timeout`, or 30 seconds for Slack. Past it, the send fails like any other failed delivery.
- In the TUI, a 403 during monitoring marked the header "disconnected", though the connection worked. The header now stays connected, as in the dashboard and stats views, and the monitor status row shows `access denied` with the error. A 403 still stops the monitor.
- In the TUI, the config file warnings and the export dialog's error messages showed the full path of your home folder. They now show it as `~`. The CLI warnings do the same.

## [0.1.2] - 2026-11-20

### Fixed

- A monitor in a busy org showed events twice and alerted on them twice. Each poll re-reads the 5 minutes before the last poll, and the monitor remembered only the last 5,000 events to tell old from new, so a window with more than 5,000 events brought old ones back as new. Remembered events are now forgotten by age, once they are older than the next poll's window.
- A webhook or Slack endpoint that answered with a body that never ended blocked the monitor for good, because each new byte reset the timeout. Only the status of the reply is read now, so a huge or endless body cannot hold up a poll.
- The alert engine kept a history for every user a per-user rule had ever seen, so a long run with many users grew without limit. Events past their rule's window are now dropped about once a minute.
- With Rich 15, text that held a zero-width joiner could come out narrower or wider than its column, so table columns could shift. Rich 15 counts a joiner and the character after it as one. Cutting and padding text to a width now checks the result with Rich's own measure.
- A date at the edge of the calendar with a time zone, such as `0001-01-01T00:00+05:00`, crashed the CLI. It is now a usage error that says the date is out of range.
- A `.env` file that was not UTF-8 text made the CLI print `Unexpected error: UnicodeDecodeError`, and an unreadable one gave a bare file error. Both are now a `Configuration error` that names the problem with `.env`.
- The export path check crashed on a lone surrogate character and passed a path with a null character, which then failed when the file was written. Both are now refused with a message.
- A webhook or Slack URL with a control character in its host could put that character into a log line or a toast. Redacted URLs are now cleaned like audit data.
- In the TUI, entry details labelled every time with the zone in effect now, so a July entry viewed in November showed a PDT time marked PST. Each time now names the zone in effect at that moment.
- The time column, the hourly and daily chart labels, and the off-hours anomaly text named only the current zone. When the data spans a daylight saving change they now name both, for example `PST/PDT`.
- The CLI `timeline` headings and the `query --today` and `--yesterday` messages now say that the days and hours are UTC.
- In the monitor's recent alerts list, a summary with CJK or emoji names wrapped onto a second row, because lines were cut by characters, not by terminal cells.
- A long error in the header wrapped onto two or three rows and took rows from the view. It is now cut to one row, and shown in full again when the window is wider.
- The export toast and the export path messages showed the full path of your home folder. They now show it as `~`.
- The config view could crash formatting the log count if the connection check gave none. It now shows `-`.
- The statistics view had two blank rows above its cards; it now has one, like the dashboard.
- `cli export --help` said the format comes from the file suffix and also showed `[default: json]`. It now shows only the first, which is what the command does.

### Changed

- TUI messages now share one style: lowercase, with `·` between a headline and its detail. For example `monitor error · <detail>`, `test failed · <detail>`, `rule <name> on`, and `not connected · <detail>` in the config view. A missing value shows `-`.
- Every reachable line and branch is now tested, and CI fails below 100% coverage. Lines that cannot run are marked `# pragma: no cover` with the reason.
- A test now checks that the commands, flags and defaults in `docs/cli.md`, and every example command in the README and the docs, match the CLI.
- Property-based tests (Hypothesis) now cover the date parser, text cleaning, CSV and TSV formula escaping, URL redaction, cell fitting and the export path check.
- Textual is now capped below version 9. A new major version can rename APIs, as Textual 8 did, so the cap is raised only after a check.

## [0.1.1] - 2026-11-19

### Fixed

- In the log browser, the filter **reset** button crashed the app with Textual 8.
- Opening entry details from the footer on an empty log table raised an error. It now shows "no entry selected".
- Pressing Ctrl+C in `cli monitor` could hang. The monitor now prints "Monitor stopped." after the poll ends, not from inside the signal handler.

### Changed

- Tests now measure branch coverage, and CI fails below 95%.

## [0.1.0] - 2026-11-19

This is the first public release. It is an unofficial, community tool and is not affiliated with Adobe.

### Added

Terminal app

- A terminal app with six views: dashboard, log browser, real-time monitor, statistics, alert rules, and config. Each view has its own key, and `?` lists every key.
- The dashboard shows the number of entries in the window, a chart of actions, the top users, and recent anomalies. It says when its charts use only the newest entries.
- The log browser shows audit entries in a table. You can filter by user, action, component, and text in the description, and page through the results. Press `Enter` to see every field of an entry.
- The monitor checks for new audit events at an interval you choose. It shows each event as it arrives and shows an alert when a rule fires. `Space` starts and stops it.
- The statistics view shows charts of actions, activity by hour and by day, and a ranking of users, for the number of days you choose.
- The alert rules view lets you turn rules on and off and test them against recent data.
- The config view shows the connection status and the settings in use, and lets you test the connection and load the settings again. It never shows the secret.
- The header shows the connection state. Each view names the kind of failure when something goes wrong: not connected, access denied, request rejected, or could not load data.
- Times in the terminal app use your local time zone, and the zone is named in the column heading.
- The layout fits terminals from 80x24 up to wide screens.
- Warnings, e.g. about the config file or a failed delivery, show as toasts. The terminal app has no log file.
- `q` quits at once, even while a request is in progress.

Command line

- A command line under `cja-audit-log-monitor cli` with commands to list, search, and query logs, and to look up a user, a component, an action, or a dashboard. The `show` command looks up one entry by its id.
- Commands for statistics, a timeline, top users, and a report that you can write to a file.
- Commands to watch for new events (`monitor` and `tail`) and to scan for anomalies (`anomalies`), once or on repeat.
- After a gap, e.g. a laptop asleep, the monitor reads the events it missed, up to 50,000 in one poll, and says how many it skipped past that. A short sign-in failure does not stop it, and Ctrl+C stops it at once.
- Commands to list the alert rules and test them against recent logs.
- Setup commands: `verify` checks the connection, `init` creates the config file, `config` shows the settings in use, and `actions` and `components` list the valid names.
- Most commands accept `-F json`. Data goes to stdout and messages go to stderr, so you can use the output in scripts. Exit codes tell you whether a command succeeded, failed, or was used incorrectly.
- Dates can be given as `YYYY-MM-DD`, `YYYYMMDD`, or a day and time. A value with no time zone is read as UTC, and times in CLI tables are in UTC.
- Each error prints one line that starts with its kind, e.g. `Configuration error:` or `Network error:`.
- `--version`, `-v` for debug logging, and `-c` to read a config file from another path.

Alerts and anomalies

- Four built-in alert rules: bulk deletes, bulk exports, deletes of sensitive components (data views, connections, filters, and calculated metrics), and bulk shares. A config file can replace them with your own rules.
- A rule can match by action, component type, and user, and you can set the count, the time window, and whether each account is counted on its own.
- Three anomaly checks: a burst of activity between midnight and 5am, one user with far more activity than the others, and one user with many deletes. The terminal app judges the hours in your local time zone, and the CLI judges them in UTC. Every off-hours anomaly names its time zone.

Notifications

- Optional delivery of alerts and anomalies to Slack and to webhooks. Delivery is off by default.
- While `anomalies --watch` runs, each anomaly reaches each channel once. A channel that failed gets it again on the next scan, and each failing channel gives its own warning.
- Messages and logs show only `https://` and the host name of a Slack or webhook URL, because the rest of the URL can hold a secret.

Export

- Export to JSON, CSV, or TSV from the terminal app and from the CLI. The CLI takes the format from the file name when `-F` is not given, writes to stdout with `-o -`, and replaces a file only with `--force`.
- Exports include the change details of each entry. When nothing matches, the file is still written, with no entries.
- In CSV and TSV, a cell that a spreadsheet could read as a formula starts with `'`. TSV uses no quotes.
- The terminal app can save every entry that matches the filters, up to 10,000, or only the page you see.

Configuration and security

- Sign-in uses an Adobe OAuth Server-to-Server credential. The tool reads the organization ID, client ID, and secret from environment variables, a `.env` file, or a config file, in that order of priority.
- The config file is created with mode 0600 in a folder with mode 0700. The tool logs a warning if other users can read it.
- Export files are created with mode 0600, because they can hold user emails and IP addresses.
- The API and sign-in addresses must use https. Plain http is allowed only for `localhost` and `127.0.0.1`.
- Error messages and debug logs never show the secret.
- Control characters in audit data, e.g. terminal escape sequences in a component name, are replaced before any output, so they never reach your terminal.
- The tool refreshes its access token before it expires and retries when the API limits the request rate.

[Unreleased]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.8...HEAD
[0.1.8]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/brian-a-au/cja-audit-log-monitor/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/brian-a-au/cja-audit-log-monitor/releases/tag/v0.1.0
