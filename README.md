# Shared CI

Reusable GitHub Actions workflows and composite actions for testing, reporting, releasing and
securing repositories. A repository calls them from a short `ci.yml` instead of carrying its own
copies of the steps, and follows the moving `latest` tag of this repository, so a change merged
here reaches every repository on its next CI run, with no pin to bump.

Every repository that uses it gets:

- the same run summary: a lint table, a test table per test level (unit, component, integration)
  and a coverage table per level and combined, readable on pull requests from forks;
- one required status check, `report / CI passed`;
- CodeQL on every pull request, Dependabot's included, and no merge while it reports an alert of
  any severity;
- a release `vX.Y.Z` for every push to the default branch that passes CI;
- Dependabot updates that merge themselves once CI passes, secret scanning and CodeQL fix pull
  requests.

Python (pytest), Node (Vitest, Jest, `node --test`) and Gradle/Android projects have a ready-made
workflow, and so do projects that build in a container image, such as C++/Qt with CMake, CTest and
gcovr. Anything else can write its own jobs and still take part in the same report through the
[test-level contract](#the-test-level-contract).

## Contents

- [Wiring a repository](#wiring-a-repository)
- [How it fits together](#how-it-fits-together)
- [The reports](#the-reports)
- [Test commands per tool](#test-commands-per-tool)
- [Coverage gates](#coverage-gates)
- [Releases](#releases)
- [Security](#security)
- [The GitHub App](#the-github-app)
- [scripts/setup_repo.py](#scriptssetup_repopy)
- [Migrating an existing repository](#migrating-an-existing-repository)
- [Private repositories](#private-repositories)
- [Upgrading](#upgrading)
- [Pinning a commit](#pinning-a-commit)
- [Workflow reference](#workflow-reference)
- [Action reference](#action-reference)
- [Developing this repository](#developing-this-repository)

## Wiring a repository

1. Create the [GitHub App](#the-github-app) once, if it doesn't exist yet.
2. Copy the caller templates into the repository's `.github/workflows/`:

   | Template | Becomes | For |
   | --- | --- | --- |
   | `templates/callers/python-ha.yml` | `ci.yml` | Home Assistant custom integrations |
   | `templates/callers/python-app.yml` | `ci.yml` | other Python projects |
   | `templates/callers/node.yml` | `ci.yml` | npm projects |
   | `templates/callers/gradle-android.yml` | `ci.yml` | Android apps built with Gradle |
   | `templates/callers/automerge.yml` | `automerge.yml` | every repository |
   | `templates/callers/codeql-fix-prs.yml` | `codeql-fix-prs.yml` | public repositories |
   | `templates/callers/codeql.yml` | `codeql.yml` | every public repository |
   | `templates/callers/secret-scan.yml` | `secret-scan.yml` | private repositories |

   And `templates/dependabot/{python,node,gradle}.yml` as `.github/dependabot.yml`.
3. In every copied workflow, replace `main` with the default branch and fill in the project's
   commands. The templates use this repository at `@latest`
   (`uses: shreyasajj/ci/.github/workflows/python.yml@latest`); leave that as it is (see
   [Upgrading](#upgrading)).
4. Add the rules from `templates/AGENTS-rules.md` to the repository's `AGENTS.md`.
5. Run [`scripts/setup_repo.py`](#scriptssetup_repopy) for the repository: first without
   `--apply` to read what it would do, then with it.
6. Open a pull request with the workflows. Once `report / CI passed` is green, enable auto-merge
   on it.

## How it fits together

```
caller ci.yml
  ci        -> python.yml / node.yml / gradle.yml / cpp.yml   lint, unit, component, integration, ...
  (own jobs, e.g. with a database service)                    ending with actions/test-level
  report    -> report.yml                                     tables + gates; the job "report / CI passed"
  version   -> next-version.yml                               pushes to the default branch only
  build     (the caller's own job)                            builds the assets with the version
  publish   -> publish.yml                                    tags and creates the GitHub release
```

### The test-level contract

Every test level, whether run by a shared workflow or by a repository's own job, ends with the
`test-level` action. It runs the level's command and uploads two artifacts:

- `ci-tests-<level>-<id>`: the JUnit XML files, plus `outcome.json` (the command's result, and the
  test names that were expected to leave results);
- `ci-coverage-<level>-<id>`: the coverage files in the tool's own format (Cobertura XML, LCOV,
  JaCoCo or Kover XML, OpenCover, Clover).

`<level>` is `unit`, `component` or `integration`. The command sees two environment variables:
`CI_RESULTS_DIR` (write JUnit XML there) and `CI_COVERAGE_DIR` (write coverage there, and nothing
else: any file the coverage globs collect that is not coverage fails the report).

The `report` job of the caller downloads every `ci-tests-*` and `ci-coverage-*` artifact of the
run, each into a folder named after it, whether the run has one such artifact or many. That is the
whole interface, so a hand-written job takes part in the same report. It should also list the levels
it runs in a `test-levels` output (comma separated), as the language workflows do: the report then
fails if the job succeeded but its level left no results, instead of showing the level as not in
this repository.

```yaml
  integration:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    outputs:
      test-levels: integration
    services:
      postgres:
        image: postgis/postgis:17-3.5@sha256:<digest>
        env:
          POSTGRES_PASSWORD: test
        ports: ["5432:5432"]
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: shreyasajj/ci/actions/node-setup@latest
      - uses: shreyasajj/ci/actions/test-level@latest
        with:
          level: integration
          command: >-
            JEST_JUNIT_OUTPUT_DIR="$CI_RESULTS_DIR" npx jest --ci tests/integration --coverage
            --collectCoverageFrom='src/**' --coverageReporters=cobertura
            --coverageDirectory="$CI_COVERAGE_DIR" --reporters=default --reporters=jest-junit

  report:
    needs: [ci, integration]
    ...
```

Never put event data (`${{ github.event.* }}`, branch names, pull request titles) into a level
command, a lint command or any other command input: the input is run as a shell command, so that
is a script injection. Pass such values through `env:` and read them as shell variables.

### Images and kept files

Two optional inputs of python.yml, node.yml and gradle.yml serve level commands that run their
tests in Docker, or that leave files worth keeping; with them empty nothing changes (their steps
are skipped).

- **`image-context`** (with `image-file`, `image-tag`, `image-target`, `image-build-args`): each
  level job builds that image before its tests with `actions/level-image` (docker/build-push-action
  with a `type=gha` layer cache) and loads it into the runner's docker as `image-tag`; the command
  sees the name as `CI_IMAGE`. The cache is the repository's GitHub Actions cache, scope
  `level-image-<image-tag>`, so every job and run that builds the same tag shares it: the level
  jobs of a run start together, so on a cold cache each builds the image once, and later runs
  (and pull requests, from the default branch's entries) load the layers instead. A failed cache
  write never fails the build. A `run:` command cannot do this itself: buildx's GitHub Actions
  cache needs a token GitHub gives to action steps only. Layers count against the repository's
  10 GB cache; GitHub evicts the oldest entries beyond it. cpp.yml has no image input: its jobs
  run in a container, which has no docker. For a level command that builds its own image
  otherwise, use the loaded one when `CI_IMAGE` is set.
- **`artifacts`** (also in cpp.yml, and in `test-level` for hand-written jobs): newline list of
  paths or globs, relative to `working-directory`, a leading `!` excluding. Each level job uploads
  the matching files as the artifact `files-<id>`, where `<id>` is the level's id (`unit`, or
  `<name>-unit` for a named call), when its tests end, also when they fail, kept 7 days. The report
  reads only `ci-tests-*` and `ci-coverage-*` and the release only `release-*`, so these names
  never reach either. No file matching is a warning, not a failure. A re-run of the level job
  replaces the earlier attempt's `files-<id>` (`overwrite: true`), so the run keeps one per level.

```yaml
    with:
      image-context: native/dev
      image-tag: app-dev
      integration: sh test/ci-level.sh integration   # runs docker run "$CI_IMAGE" ...
      artifacts: test/shots/*.png
```

### Passing files to a level

A level can use files an earlier job of the same run uploaded, such as a build that several jobs
test. The later call lists the artifacts, and needs the job that uploads them:

```yaml
  tests:
    needs: build-once
    uses: shreyasajj/ci/.github/workflows/cpp.yml@latest
    with:
      download-artifacts: files-build-*
      integration: sh ci/test-built.sh "$CI_INPUTS_DIR"
```

The files of all matching artifacts are merged into `$CI_INPUTS_DIR`, without their file modes (use
a tar file to keep them). A name that matches nothing is no error, so the command must check for
what it can't do without. cpp.yml and python.yml have the input; hand-written jobs can use
`actions/download-inputs` (input `artifacts`). Don't use it in a job that builds a release.

### Testing on several platforms

Two actions decide on which systems a repository's tests run. Both read one list of them, the
platform matrix:

```json
{"schema": 1, "targets": [
  {"id": "alpine-3.25", "platform": "Alpine 3.25", "image": "alpine:3.25@sha256:…",
   "tags": ["musl", "busybox"], "method": "container", "interval_days": 7, "max_age_days": 14},
  {"id": "television", "method": "real-device-only", "evidence": "2026-12-20 by hand"}
]}
```

Only `id` is required; `runs-on` is `ubuntu-latest` if not given, and an image must have a digest. A
target with a `blocker` (a text that says why), or with the method `real-device-only` or
`not-available`, never gets a job.

**Which platforms a change needs** is what [change-plan](#change-plan) answers, from rules such as:

```toml
schema = 1

[classes.docs]
paths = ["docs/**", "**/*.md"]
plan = "none"                     # needs no platform

[classes.packaging]
paths = ["packaging/**"]
plan = "expand"                   # needs all of tiers.pr, with every test selected

[classes.fetch]
paths = ["src/fetch.py"]
capabilities = ["integrity"]

[capabilities.integrity]          # one platform for each need: the first of tiers.pr with its tags
needs = [{ tags = ["glibc"], select = "integrity" }, { tags = ["musl"], select = "integrity" }]
negative = ["truncated-download"] # failure cases that go with it

[tiers]
pr = ["fedora-45", "alpine-3.25"]
```

A changed file takes every class it matches, a renamed one by both names. Doubt adds platforms, never
removes them: a file of no class, a change of the rules or the matrix, and a run without a known
difference (a manual run, a new branch) need all of `tiers.pr`. Rules that ask for something no
platform of the tier has are an error.

```yaml
  plan:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    outputs:
      matrix: ${{ steps.plan.outputs.matrix }}
      legs: ${{ steps.plan.outputs.legs }}
      required-results: ${{ steps.plan.outputs.required-results }}
    steps:
      - uses: actions/checkout@<commit> # with persist-credentials: false
      - id: plan
        uses: shreyasajj/ci/actions/change-plan@latest
        with:
          targets: tests/platforms/matrix.json
  platforms:
    needs: plan
    if: needs.plan.outputs.legs != '0'
    strategy:
      fail-fast: false
      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}
    uses: shreyasajj/ci/.github/workflows/cpp.yml@latest
    with:
      name: platform-${{ matrix.id }}
      container: ${{ matrix.image }}
      integration: sh tests/platforms/run "${{ matrix.select }}"
  report:
    needs: [ci, plan, platforms]
    if: always()
    # ... as before, with
      required-results: ${{ needs.plan.outputs.required-results }}
```

The plan only adds jobs. Never put the repository's other tests behind it.

**Every platform now and then** is what [rotation](#rotation) does in a scheduled workflow, whose jobs
are `select`, the matrix as above, and `record`. The dates of the last tests are kept as the artifact
`rotation-state` of that workflow, so it needs no write access; only its scheduled and manual runs on
the default branch are believed. `record` fails when a target has not passed for more than its
`max_age_days`. Give the workflow a concurrency group of its own that doesn't cancel.

### Several levels in one job

By default each level has a job of its own, which sets up and builds for itself. When a level's own
tests take seconds, that job is nearly all setup. `combine-levels` of cpp.yml and python.yml runs
the levels it lists in one job, after one setup:

```yaml
      combine-levels: unit component       # python.yml also takes lint
      setup-combined: sh ci/setup.sh test  # cpp.yml only; without it, setup
```

- The job, and so the check, is that of the first of them: `ci / unit` above, and there is no
  `ci / component`. The levels not listed keep their own, and without the input nothing changes.
  `timeout-minutes` is for the whole job.
- They run in the order lint, unit, component, integration. One that fails fails the job, but the
  next ones still run and upload. A failed setup skips them all.
- The artifacts keep their names (`ci-tests-<level>-<id>`), so the report and its gates don't change.
- The working directory is shared, so a level's command that builds first finds the build done.
  Coverage counters (`*.gcda`) are removed before each level. Files matching `artifacts` that an
  earlier level left are uploaded again with the next one's.
- Everything else is each level's own (`test-level`'s `isolate`): `HOME`, the `XDG_*` directories,
  `XDG_RUNTIME_DIR` and `TMPDIR` are new and removed afterwards; `DISPLAY`, `WAYLAND_DISPLAY`,
  `XAUTHORITY` and `DBUS_SESSION_BUS_ADDRESS` are unset; processes it leaves running are stopped and
  named in a warning. A tool the setup put under `HOME` must be found by an absolute path. git
  still reads the job's own global configuration.
- An unknown name, a single name or a level without a command fails every job of the call.

Combining makes one longer job of several short ones: it saves runner time, but the report is later
if the combined job becomes the slowest of the run.

### Caches

Nothing is cached unless a caller asks (`level-image`'s layers aside). Three inputs keep something
between runs:

| Input | Workflow | Keeps |
| --- | --- | --- |
| `cache-paths` with `cache-key` | cpp.yml | The directories you name: restored after the setup, saved after the tests. |
| `compiler-cache: ccache` | cpp.yml | What ccache compiled in the level commands. The setup installs ccache; a build inside `setup` is not covered, because ccache is only there afterwards. |
| `pip-cache` with `pip-cache-paths` | python.yml | What pip downloaded. |

```yaml
      setup: ci-install gcc-c++ cmake ninja-build ccache
      compiler-cache: ccache
      cache-paths: test-data
      cache-key: test-data
      cache-key-files: ci/fetch-test-data.sh
      cache-key-commands: rpm -q qt6-qtbase-devel
```

- **Exact keys.** The key is `<cache-key>-<hash>-<cache-key-suffix>`. The hash covers the runner's
  system and architecture, the container image, the content of `cache-key-files` and the output of
  `cache-key-commands`; the job summary lists them. They are stored with the content, and restored
  content made from anything else is deleted, after which the job goes on as without a cache.
  `cache-restore-prefix` also accepts an entry with another suffix, never one with another hash.
- **ccache's entries** are one per call (`name`) and job, because only the first job to finish can
  save a key. A job without an entry of its own starts from the newest of the call's other jobs with
  the same hash, which may not help: a job that combines levels and one that doesn't can compile with
  other hashes. Before saving, objects that no saved run used for 7 days are dropped, so an entry
  stays near the size of the builds of a week, and at most 1 GB.
- **Only the default branch saves**: its pushes, schedules and manual runs. Every branch can restore
  what it saved, so a pull request must not be able to write it, and doesn't. `cache-save: never`
  turns saving off; `always` is for testing the cache itself.
- **Only passing jobs save**, and never test results, coverage, credentials, signing material or
  virtual environments: a path or file with such a name is refused. This goes by name, so don't put
  a secret in a cached directory under another one.
- **Releases use none of it.** There is no such input on any job that builds what is released, and a
  hand-written one must not add a cache. `workflow-policy: true` (cpp.yml, python.yml) or the
  [workflow-policy](#workflow-policy) action checks that.

ccache 4.9 (Ubuntu 24.04) does not know `-fprofile-update=atomic` and compiles such files every time.
With `CCACHE_IGNOREOPTIONS=-fprofile-update=atomic` in the input `env` it caches
them, and still passes the option to the compiler; don't change the option without changing a file in
`cache-key-files`.

GitHub keeps 10 GB per repository and drops entries unused for 7 days. To make a bad entry
unreachable, change `cache-key`.

### The report job

A job in a reusable workflow can't `need` a job of its caller, so the report and gate live in the
caller: every caller ends with a job named `report` that calls `report.yml` with `needs` on all its
other CI jobs, `if: always()` and `needs: ${{ toJSON(needs) }}`. The job inside `report.yml` is
named `CI passed`, so the check is `report / CI passed` everywhere, and that is the only required
status check. It fails when any needed job failed or was cancelled, when any level's tests failed
or left no results, when a coverage file is unusable, or when a gate is not met. It also fails
closed on what it cannot account for: a level that a successful needed job lists in its
`test-levels` output but that has no `ci-tests-<level>-*` artifact, and any downloaded file or
folder that is not inside its own `ci-tests-<level>-<id>` or `ci-coverage-<level>-<id>` folder.

**Re-runs.** "Re-run failed jobs" keeps the artifacts of the jobs it does not re-run, and a
re-run job uploads its artifacts again under the same names. The report takes each name from the
latest attempt that uploaded it, so after re-running a failed level it combines that level's new
results with the earlier attempt's results of the others. GitHub gives artifacts no attempt number
and their ids do not grow with time (a re-run's artifact often has a lower id than the one it
replaces), so "latest" means the newest `created_at`, and the higher id only breaks a tie. If that
artifact has expired, its results count as missing; an older attempt's artifact is never used
instead.

**Results that must be there.** A skipped job doesn't fail the report, and neither does a level
that no job ran. When a job decides at run time which jobs run, name what they must leave in
`required-results`: the report then fails, naming it, when a test artifact is absent or holds no
test case, whatever became of its job.

```yaml
      required-results: ${{ needs.plan.outputs.required-results }}  # ci-tests-integration-platform-x …
```

### How versions resolve

The workflows call this repository's actions with the self-repository syntax,
`uses: $/actions/<name>`, which GitHub resolves to the same repository at the same commit as the
workflow or action file (checked on runner 2.338.2 for a reusable workflow and for an action
nested inside another composite action). Each `uses: shreyasajj/ci/...@latest` of a caller is
resolved to one commit, and every nested `$/` action and script runs from that same commit, so a
run never mixes versions, even when `latest` moves while it runs.

A caller's own job that uses an action directly (`uses: shreyasajj/ci/actions/test-level@latest`)
resolves that action the same way, and so do its own `$/` uses: python-setup and node-setup, used
directly at a commit, ran `$/actions/job-env` from that same commit (checked on CI while the
default branch had no `actions/` directory at all). Separate `uses:` lines are resolved
separately (a reusable workflow when the run starts, an action when its job starts), so a release
made while a run is in progress can reach a later job's direct action uses; re-run the workflow if
that ever matters.

`codeql-fix-prs.yml` checks out `scripts/` from `job.workflow_repository` at `job.workflow_sha`,
the commit the workflow ran from, using the caller's `GITHUB_TOKEN`. That only works because this
repository is public: **keep shreyasajj/ci public.** Private callers depend on it too (a private
repository on a personal account can call workflows from a public one).

### Forbidden hosts

A required check that downloads from one unreliable host stops every merge while that host is down.
`forbid-hosts` keeps such a dependency from coming back: the lint job fails when a tracked file
mentions a listed host, and `forbid-hosts-allow` names the few files that may, such as a scheduled
workflow that tests against the live host and is not required.

```yaml
    with:
      forbid-hosts: |
        archive.example.org
        ci/setup-live.sh
      forbid-hosts-allow: |
        .github/workflows/live.yml
        ci/setup-live.sh
```

- **Entries.** A host name matches as a whole, in any case, with its subdomains:
  `archive.example.org` is found in `https://archive.example.org/key` and
  `eu.archive.example.org`, not in `my-archive.example.org` or `archive.example.org.net`. An entry
  with a slash is a path of the repository, matched as text in the same way (a directory also
  covers the files in it). List the allowed files themselves, as above, so that no other file runs
  them: it would depend on the host without naming it. A path put together from variables, or
  relative to another directory, is not recognised.
- **Files.** Every git-tracked text file of the repository, whatever its type and including
  comments: workflows, shell, Dockerfiles, compose files, Python, CMake, TOML, YAML, JSON, sources
  and tests. Left out are Markdown, reStructuredText and AsciiDoc files, `LICENSE`, `COPYING`,
  `NOTICE`, `AUTHORS`, `README` and `CHANGELOG` files without a suffix or in `.txt`, the `.txt`,
  `.html` and `.svg` files under `doc/` or `docs/`, binary files, symbolic links and submodules.
  The whole repository is scanned, whatever `working-directory` is, and the globs are relative to
  its root (`*` stays within a directory, `**` crosses directories).
- **The caller's own list** is not a mention: in a YAML file, the lines under `forbid-hosts:` and
  `forbid-hosts-allow:` that hold only one of the entries are skipped. The same host elsewhere in
  that file still fails.

Each mention is an annotation on its line and a row in the job summary. The check also runs after a
failed lint or set-up step. With `lint` empty, the job runs it without setting the project up.

## The reports

All three are written to the run's summary page (`$GITHUB_STEP_SUMMARY`), as annotations and as
artifacts only: no pull request comments and no check runs, so they work on pull requests from
forks with a read-only token. The `report` job also prints its Markdown in the job log (group
"Report Markdown").

### Lint

One row per check from the `lint` input. Every check runs, even after one failed; the output of
each failed check (first 300 lines) is in a collapsible section, and the job fails at the end if
any check failed.

```
## Lint

| Check | Result |
|---|---|
| ruff check | ✅ passed |
| ruff format | ❌ failed |

### Output of the failed checks

<details><summary>ruff format (9 lines of output)</summary> ... </details>
```

### Tests

A summary row per level, then a section per level that ran: one row per test file or program
(passed, failed, skipped, time), the failed and skipped tests with their messages, and rows for
programs that crashed or left no results. A level the repository doesn't have shows as
"not in this repository" and does not fail the run. When several jobs upload the same level, each
row is prefixed with the job's id (`example-node: tests/unit/initials.test.js`).

```
| Level | Result | Passed | Failed | Skipped | Lines | Functions | Branches |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| unit | ✅ passed | 204 | 0 | 0 | 99.2% | 66.6% | 100.0% |
| component | ⏭️ not in this repository | – | – | – | – | – | – |
| integration | ✅ passed | 1 | 0 | 0 | 62.5% | – | – |
| Combined | ✅ meets the 100% gate | – | – | – | **100.0%** | 100.0% | 100.0% |

### Unit tests

204 passed, 0 failed, 0 skipped

| Test | Passed | Failed | Skipped | Time |
| --- | ---: | ---: | ---: | ---: |
| tests.test_report | 39 | 0 | 0 | 0.05s |
...
```

### Coverage

The Lines, Functions and Branches columns above: each level's own coverage and **Combined**, the
line-level union of all levels and languages merged by ReportGenerator (never an average of
percentages). Below the tables a collapsible per-file table shows the lines covered per level and
combined, with repository-relative paths:

```
| File | Unit | Component | Integration | Combined |
| --- | ---: | ---: | ---: | ---: |
| examples/node/src/text.js | 50.0% | 50.0% | – | 100.0% |
| examples/python/example/text.py | 62.5% | – | 62.5% | 100.0% |
```

Source files no test touches count as 0%, provided the tool is told about them (see
[Test commands per tool](#test-commands-per-tool)). A failed level's coverage is marked
"(coverage incomplete: level failed)", since the tool may have stopped before writing it.
Percentages are cut, not rounded, so 99.96% shows as 99.9%.

## Test commands per tool

`python.yml` and `gradle.yml` build the command for you; `node.yml`, `cpp.yml` and hand-written jobs
give the full command. Each command writes JUnit XML into `$CI_RESULTS_DIR` and coverage into
`$CI_COVERAGE_DIR`.

**Coverage formats:** LCOV and XML (Cobertura, JaCoCo, Kover, OpenCover, Clover). JSON coverage
such as Istanbul's `coverage-final.json` is **not supported** (ReportGenerator has no JSON parser)
and fails the report; use an `lcov` or `cobertura` reporter. coverage.py's `.coverage` data file is
not collected; convert it with `coverage xml`.

### pytest (python.yml)

`python.yml` runs, for each level,

```
python -m pytest --junitxml="$CI_RESULTS_DIR/junit.xml" --cov=<source> --cov-branch \
  --cov-report=xml:"$CI_COVERAGE_DIR/coverage.xml" <the level's input>
```

with one `--cov` per path in `source`, which makes files under `source` that no test imports count
as 0%. The level input is pytest arguments, such as `tests/unit` or `tests -m "not slow"`.
pytest-cov is installed if `install` didn't install it.

### Vitest 4 or later

Needs `@vitest/coverage-v8` (or `-istanbul`).

```
npx vitest run tests/unit --coverage --coverage.include='src/**'
  --coverage.reporter=cobertura --coverage.reportsDirectory="$CI_COVERAGE_DIR"
  --reporter=default --reporter=junit --outputFile.junit="$CI_RESULTS_DIR/junit.xml"
```

`coverage.include` is required: since Vitest 4 it is what makes files no test loads count as 0%
(`coverage.all` was removed; Vitest 3 and older need `--coverage.all` as well). Vitest's
`coverage.clean` (on by default) empties `reportsDirectory` before each run, so if one level runs
Vitest more than once, give each run its own subdirectory of `$CI_COVERAGE_DIR` or pass
`--coverage.clean=false`, or the last run wipes the others' coverage.

### Jest

Needs `jest-junit`.

```
JEST_JUNIT_OUTPUT_DIR="$CI_RESULTS_DIR" npx jest --ci tests/unit --coverage
  --collectCoverageFrom='src/**' --coverageReporters=cobertura
  --coverageDirectory="$CI_COVERAGE_DIR" --reporters=default --reporters=jest-junit
```

`--collectCoverageFrom` includes untested files. Put the test path before `--reporters` (an array
option that would swallow a trailing path), or use `--testPathPatterns`. Don't use
`--roots tests/unit`: files outside the roots are not collected for coverage.

### node --test with c8

```
npx c8 --all --include='src/**' --reporter=cobertura --reports-dir="$CI_COVERAGE_DIR"
  --temp-directory="$RUNNER_TEMP/c8-tmp"
  node --test --test-reporter=spec --test-reporter-destination=stdout
  --test-reporter=junit --test-reporter-destination="$CI_RESULTS_DIR/junit.xml"
  'tests/unit/**/*.test.js'
```

`--all --include` includes untested files. `--temp-directory` is required: c8's default temporary
directory is inside the reports directory, and its raw V8 JSON files there would fail the report.
Pass a quoted glob, not a directory (`node --test tests/unit/` fails with "Cannot find module").

### Gradle (gradle.yml)

`gradle.yml` runs `./gradlew <the level's tasks> --continue`, collects JUnit XML from
`**/build/test-results/**/*.xml` and coverage from its `coverage` globs. Include the coverage report
task in the level's tasks:

| Plugin | Tasks | Report (matched by the default globs) |
| --- | --- | --- |
| JaCoCo | `test jacocoTestReport` (with `xml.required = true`) | `build/reports/jacoco/**/*.xml` |
| Kover | `test koverXmlReport` | `build/reports/kover/report*.xml` |
| Android Gradle plugin | `testDebugUnitTest createDebugUnitTestCoverageReport` (with `enableUnitTestCoverage = true` on the debug build type) | `build/reports/coverage/test/**/report.xml` |

JaCoCo and Kover name source files by package only; `test-level` resolves them to repository paths
by searching the Gradle build (`scripts/jacoco_paths.py`) and prints a warning for any file it
can't place. With `--continue`, a level whose tests fail may have no coverage (Gradle skips the
report task of failed tests); the report marks it incomplete.

### CTest and gcovr (cpp.yml)

For a CMake project built with gcov coverage (`--coverage`), give each level a script such as
this (from plasma-ambient's `ci/run-level.sh`; `examples/cpp/run-level.sh` is the same):

```sh
level=$1
cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug -DPROJECT_COVERAGE=ON
cmake --build build -j"$(nproc)"
find build -name '*.gcda' -delete
status=0
ctest --test-dir build -L "$level" --output-on-failure \
      --output-junit "$(realpath "$CI_RESULTS_DIR")/$level.xml" || status=$?
gcovr --root . --filter src/ --exclude-noncode-lines \
      --cobertura "$CI_COVERAGE_DIR/coverage.xml" --print-summary build
exit "$status"
```

and call it as `unit: sh ci/run-level.sh unit` and so on.

- Give every test its level as a CTest label (`set_tests_properties(<test> PROPERTIES LABELS unit)`),
  so `ctest -L <level>` runs that level only.
- `--output-junit` is relative to the build directory, so pass an absolute path.
- Deleting the `.gcda` files before the tests keeps the counts of an earlier run out of a reused
  build directory. gcovr reads the `.gcno` file of every compiled file, so a compiled file no test
  runs counts as 0%; a file that is not compiled into any target is not counted at all.
- The tests' status is kept and the coverage is written even when they fail.
- `--exclude-noncode-lines` drops lines that hold no code (lone braces), to which GCC attributes
  exception clean-up.
- gcovr names files relative to `--root` and writes the root, as given, into `<sources>`. With a
  relative root (`--root .`) the report shows those relative names, and they merge with other
  jobs' coverage of the same files, from the runner or from a container. With an absolute root
  inside a container they start with the container's workspace, `/__w/<repo>/<repo>/`; the report
  makes only the runner's workspace relative, so it shows them as they are and they merge only
  with coverage from containers.
- Qt tests that need no display run with `QT_QPA_PLATFORM=offscreen`; tests that use D-Bus run
  under `dbus-run-session --`, so they get a private session bus.

## Coverage gates

The standard is 100% line coverage, combined across all levels. Each repository opts in by passing
`gates` to `report.yml`, one `<key>=<percent>` per line:

```yaml
    with:
      needs: ${{ toJSON(needs) }}
      gates: combined=100
```

Keys are `combined`, `unit`, `component` and `integration`; only lines are gated. Without a
combined gate the Combined row shows "✅ 100%" or "⚠️ below the 100% standard" and never fails the
run. With a gate it shows "✅ meets the N% gate" or "❌ below the N% gate" and fails the run when not
met. A gate on a level the repository doesn't have, or with no coverage data, fails the run.

## Releases

Every push to the default branch that passes CI is released. There is no release branch and no
hand-made tag.

1. `next-version.yml` reads the commits since the latest `vX.Y.Z` tag reachable from the commit and
   computes the next version: a `!` after the type (`feat!:`) or a `BREAKING CHANGE:` footer ->
   major; `feat:` -> minor; **anything else -> patch**, including `fix(deps):` and commits without a
   conventional prefix. With no tag yet, the version is `initial-version` (default `0.1.0`): set it
   to continue from the repository's current version. With no commits since the latest tag (a
   re-run of an already released commit), `release` is `"false"` and nothing is built or published.
   The notes list the commit subjects grouped under Breaking changes, Features, Fixes and Other,
   at most 200 of them (the newest), followed by "… and N more commits" when there are more.
2. The caller's own `build` job builds the assets with that version and uploads them as artifacts
   named `release-*`, with `overwrite: true` as in the templates: a re-run of `build` then
   replaces the earlier attempt's artifact. Without it the run keeps both, and publish's
   download-artifact takes the one with the higher id, which is not always the newer one.
3. `publish.yml` tags `vX.Y.Z` at the commit and creates the GitHub release with every `release-*`
   artifact attached (marked latest).

**Versions are never committed back.** The version lives in the tag and is stamped into the built
assets only: `ha-package` stamps `manifest.json` inside the zip, `npm version --no-git-tag-version`
changes `package.json` inside the build job only, Gradle reads `VERSION_NAME` and `VERSION_CODE`
from the environment. There is no bot push to the default branch and no ruleset bypass.

**Ordering.** On pushes to the default branch the whole workflow runs in the concurrency group
`release` without cancelling; pull requests get a group per ref and cancel older runs:

```yaml
concurrency:
  group: ${{ github.event_name == 'push' && 'release' || format('ci-{0}', github.ref) }}
  cancel-in-progress: ${{ github.event_name != 'push' }}
```

GitHub keeps only the newest pending run of a group, so when several pushes land quickly an
in-between one may not be released on its own; its changes are in the next release, whose version
and notes cover every commit since the last tag. "Every push releases" means "the default branch is
always released". Before tagging, `publish.yml` checks that the commit is still the tip of the
default branch and stops with a notice if not, so an older commit is never tagged after a newer one.
It fails if the tag already exists at another commit. Keep the concurrency block and the
`release == 'true'` condition on `build` and `publish` as in the templates: the publish checks rely
on them.

**Recovery.** If the release or the tag move fails, use **Re-run failed jobs**, not "Re-run all
jobs". The re-run keeps the computed version and sees the tag at this commit; a full re-run
computes `release=false` because the commit is already tagged. If a test level failed, so that
`report / CI passed` failed and nothing was released, "Re-run failed jobs" is also the way to go:
it re-runs the level, the report (which reads the level's new results, see
[Re-runs](#the-report-job)) and then the release.

Releases are created with `GITHUB_TOKEN`, so they do **not** trigger `on: release` workflows in the
same repository. Do follow-up work (pushing an image, deploying) in the `build` job or in a job after
`publish`.

### Stamping the version

- **Home Assistant:** `hacs.json` with `"zip_release": true` and `"filename": "<domain>.zip"`.
  `ha-package` zips `custom_components/<domain>` with the version in `manifest.json` and uploads it
  as `release-ha-zip`. The repository's `manifest.json` keeps a placeholder version.
- **npm:** `npm version "$VERSION" --no-git-tag-version --allow-same-version --ignore-scripts`
  before building (no lifecycle scripts, and no failure when `package.json` already holds that
  version).
- **Python:** the template rewrites the static `version = "..."` line of `[project]` in the build's
  `pyproject.toml` and fails with an error when there is none (for example `dynamic = ["version"]`).
  With setuptools-scm, set `SETUPTOOLS_SCM_PRETEND_VERSION` instead.
- **Android:** `versionCode = major * 1000000 + minor * 1000 + patch` (minor and patch stay below
  1000), never the run number, which restarts when a workflow is renamed. When migrating, choose
  `initial-version` so the first code is above every code already published. In
  `app/build.gradle.kts`:

  ```kotlin
  android {
      defaultConfig {
          versionName = System.getenv("VERSION_NAME") ?: "0.0.0-dev"
          versionCode = System.getenv("VERSION_CODE")?.toInt() ?: 1
      }
      signingConfigs {
          create("release") {
              System.getenv("SIGNING_STORE_FILE")?.let { storeFile = file(it) }
              storePassword = System.getenv("SIGNING_STORE_PASSWORD")
              keyAlias = System.getenv("SIGNING_KEY_ALIAS")
              keyPassword = System.getenv("SIGNING_KEY_PASSWORD")
          }
      }
      buildTypes {
          release { signingConfig = signingConfigs.getByName("release") }
      }
  }
  ```

- **Docker images:** build and push in the `build` job with `packages: write` on that job only.

## Security

- **Dependabot** (`templates/dependabot/`): the project's ecosystem and `github-actions`, weekly,
  grouped, a 7-day cooldown (security updates are not delayed), commit prefix `fix(deps)` (a patch
  release). Callers use shreyasajj/ci at `@latest`, which Dependabot does not update, so it needs
  no entry for this repository.
- **Pinned dependencies:** the cooldown only protects what Dependabot controls, so CI installs
  nothing it doesn't pin. Actions are pinned to a commit SHA, npm installs with `npm ci` from
  `package-lock.json`, and Python projects install from lock files made with
  `pip-compile --generate-hashes` (a `requirements-*.in` file of direct dependencies, compiled to
  the `.txt` that CI installs), so indirect dependencies are pinned too. A release published a
  moment ago, even a malicious one, reaches a repository only as a Dependabot pull request a week
  later; security updates come at once. `python-setup` installs pytest-cov and coverage only when
  the project's install did not, at the versions in `actions/python-setup/requirements-cov.txt`.
- **Auto-merge** (`automerge.yml` -> `dependabot-automerge.yml`): on every pull request opened by
  Dependabot from this repository, for every update type including majors, it enables
  `gh pr merge --auto --squash` with a GitHub App token. GitHub merges once `report / CI passed`
  passes, and because the merge is made by the App, it starts the default branch's CI and release
  (a merge made with `GITHUB_TOKEN` would not). Without the App secrets it ends with a warning.
  Pull requests from anyone else are never auto-merged.
- **Ruleset** (`templates/ruleset.json`, named `default branch`): on the default branch, a pull
  request is required (no approvals), `report / CI passed` must pass and be up to date, deletion and
  force pushes are blocked; repository admins may bypass, for emergencies only. Without the required
  check, `--auto` would merge at once. A code scanning rule also blocks the merge while CodeQL
  reports an alert on the pull request, at every level: security alerts from low to critical and
  other alerts from note to error. Fix the alert, or dismiss it with a reason on the pull request.
  The rule also blocks while the CodeQL analysis is still running or when a pull request has no
  CodeQL results, so every public repository needs `codeql.yml`. It judges the alerts of the pull
  request; alerts already open on the default branch do not block.
- **CodeQL** (`templates/callers/codeql.yml` -> `codeql.yml`): every public repository runs it
  through the shared workflow, not through GitHub's default setup. Default setup does not analyse
  pull requests opened by Dependabot (their `CodeQL` check is neutral, "configurations not found"),
  so the ruleset would block every one of them; it also can't build every Kotlin/Android project.
  Default setup must stay off, which `setup_repo.py` sees to: enabling it disables the workflow and
  blocks its uploads. With `queries: ""` the workflow runs the same query suite as default setup.
  CodeQL 2.27.6 analyses Kotlin **below 2.4.30** only; a repository on a newer Kotlin fails the
  java-kotlin analysis until CodeQL catches up.
- **CodeQL fix pull requests** (`codeql-fix-prs.yml`, daily and on demand): for each open alert it
  asks GitHub's Autofix API for a fix and opens a pull request from `security/codeql-<n>-<sha>`, or an
  issue (`Security: review CodeQL alert #<n>`) when no fix is possible. It never checks out or runs
  the generated code. These pull requests are **never auto-merged**: review and merge them yourself.
  An alert that already had a fix pull request (open, merged or closed) is left alone, so closing a
  fix pull request without merging means no new one for that alert and no issue. An alert whose
  Autofix stays `outdated` is retried on every run and only logged, never turned into an issue.
- **Secret scanning** with push protection on public repositories (`setup_repo.py` turns it on);
  `secret-scan.yml` (gitleaks over the whole history) for private ones.
- **Dependency review** on pull requests in python.yml, node.yml and gradle.yml
  (`dependency-review` input; public repositories only).

## The GitHub App

A merge or push made with a workflow's `GITHUB_TOKEN` starts no other workflow, so Dependabot
merges would never be released and fix pull requests would never run CI. One GitHub App on the
owner's account solves this for every repository. Create it once:

1. GitHub -> Settings -> Developer settings -> GitHub Apps -> **New GitHub App**. Any name and
   homepage URL; untick **Webhook: Active**.
2. **Repository permissions**, all **Read and write**: Contents, Pull requests, Workflows, Issues,
   Code scanning alerts (security events). Metadata stays Read-only. Leave everything else at
   No access.
3. **Where can this GitHub App be installed:** Only on this account. Create it, note the
   **App ID**, and under **Private keys** generate a key (a `.pem` file). Keep the file outside any
   repository.
4. **Install App** -> your account -> **All repositories**.
5. For each repository, store the ID and key as `CI_APP_ID` and `CI_APP_PRIVATE_KEY`, both as
   **Actions** secrets and as **Dependabot** secrets (runs started by Dependabot see only Dependabot
   secrets). `setup_repo.py` does this:

   ```sh
   export CI_APP_ID=123456
   export CI_APP_PRIVATE_KEY_FILE=~/keys/ci-app.private-key.pem
   python3 scripts/setup_repo.py OWNER/REPO            # dry run
   python3 scripts/setup_repo.py OWNER/REPO --apply
   ```

## scripts/setup_repo.py

```
python3 scripts/setup_repo.py OWNER/REPO [--apply] [--private] [--codeql advanced|default]
```

Run it from a clone of this repository with `gh` logged in as the repository's owner. Without
`--apply` it only prints the commands. Either way it first makes read-only lookups: the
repository's visibility and default branch, and its rulesets. With `--apply` it runs, in order:

1. repository settings: allow auto-merge, delete branches on merge, and (public) secret scanning
   with push protection;
2. (public) the ruleset from `templates/ruleset.json`, created, or updated if one named
   `default branch` exists;
3. `CI_APP_ID` and `CI_APP_PRIVATE_KEY` as Actions and Dependabot secrets, values from the
   environment variables `CI_APP_ID` and `CI_APP_PRIVATE_KEY_FILE` (the path of the key file),
   passed on stdin and never printed; an unset variable skips its secret with a warning;
4. (public) CodeQL default setup: turned off (`--codeql advanced`, the default), because every
   repository runs the CodeQL workflow (`codeql.yml`). `--codeql default` turns it on, only for a
   repository that has no `codeql.yml`: GitHub's docs say that turning default setup on disables an
   existing CodeQL workflow and blocks its uploads. If GitHub refuses the change (403: archived or
   no Advanced Security; 409: another default setup change is being validated; 422: the repository
   is not in the required state, for example no language default setup supports), it warns and
   carries on.

It stops at the first other failure. Visibility comes from the repository; `--private` only
confirms it and exits with an error on a public repository. It prints a warning for every other
active ruleset on the default branch, with its required checks and the exact
`gh api -X DELETE repos/OWNER/REPO/rulesets/<id>` command, but never deletes one.

## Migrating an existing repository

1. Run `setup_repo.py OWNER/REPO` without `--apply` and read its warnings. An older ruleset that
   requires another check (such as `CI passed`) will block every merge once the new CI reports
   `report / CI passed`. The ruleset also needs CodeQL results on every pull request, and the
   script turns CodeQL default setup off, so once it is applied nothing merges until the pull
   request with `codeql.yml` is in.
2. Apply it, then open the pull request with the new workflows (and remove the workflows they
   replace: old release scripts, re-dispatch workarounds, older auto-merge designs).
3. Once the new CI is green on that pull request, delete the old ruleset with the command from the
   warning, then merge.
4. Check the first release on the default branch: the version continues from `initial-version`,
   and for Android the `versionCode` must be above the highest one already published.

A repository that already uses the shared CI but is still on CodeQL default setup moves in this
order:

1. Add `templates/callers/codeql.yml` as `.github/workflows/codeql.yml` on a branch, with the
   languages default setup analysed (`gh api repos/OWNER/REPO/code-scanning/default-setup` lists
   them) and `queries: ""`.
2. Turn default setup off before pushing the branch, since it blocks the workflow's uploads: run
   `setup_repo.py OWNER/REPO --apply`, or only
   `gh api -X PATCH repos/OWNER/REPO/code-scanning/default-setup -f state=not-configured`.
3. Open the pull request and merge it once its `CodeQL` check passes. Other open pull requests need
   the new workflow too: update their branches from the default branch.

The analyses default setup left on the default branch can stay: in practice they did not disturb
later pull requests.

## Private repositories

On a personal account without GitHub Pro, a private repository can't use CodeQL code scanning,
Autofix, GitHub secret scanning, dependency review or rulesets with required checks.
`setup_repo.py` skips those (it sets the merge settings and the App secrets only), and the
`codeql.yml` and `codeql-fix-prs.yml` callers are left out. Use `secret-scan.yml` instead of secret
scanning, and set `dependency-review: false` in the language workflow. Without a required check, `gh pr merge --auto` can't wait for CI, so Dependabot
auto-merge needs its own design per repository; it is settled when the first private repository
migrates.

## Upgrading

Callers use this repository at `@latest`. Every push to `main` here that passes its CI publishes
`vX.Y.Z` and moves the `latest` tag (and `v<major>`, such as `v1`) to that commit, so a change
reaches every repository on its next CI run, with no pin to bump and no Dependabot pull request.
A nested `$/` action resolves to the same commit as the tag, so a run never mixes versions.

The trade-offs: a breaking release reaches every repository at once, so a breaking change to any
input, output or artifact name is released as a new major version, and a repository that uses
`@v1` instead of `@latest` stops at that major version. `main` of shreyasajj/ci is the only gate
before every repository runs a change, so keep its ruleset (pull request,
`report / CI passed` and the CodeQL rule) in place.

## Pinning a commit

To freeze a repository on one release, replace `@latest` with the release's full commit SHA and
keep the version in a comment, in every `uses:` of shreyasajj/ci:

```yaml
uses: shreyasajj/ci/.github/workflows/python.yml@<40-character sha> # v1.2.3
```

The SHA of a release: `git ls-remote https://github.com/shreyasajj/ci refs/tags/v1.2.3`.
Dependabot's `github-actions` ecosystem then proposes newer releases like for any other action,
after its 7-day cooldown. Go back to `@latest` to follow the releases again.

## Workflow reference

All workflows are in `.github/workflows/` and called with
`uses: shreyasajj/ci/.github/workflows/<file>@latest`. Every job sets `permissions` to the
minimum; the caller's job must grant at least what is listed under **Caller permissions**.

### python.yml

Lint, one job per test level, optional Home Assistant validation and dependency review.
Caller permissions: `contents: read`.

| Input | Default | Description |
| --- | --- | --- |
| `name` | `""` | Distinguishes several calls in one caller; part of the artifact names, so each call needs its own. |
| `python-version` | `3.13` | Python version for actions/setup-python. |
| `install` | `""` | Shell command that installs the project and its test dependencies. |
| `apt-packages` | `""` | Space or newline separated apt packages to install first, without waiting for a slow mirror (see [install-packages](#install-packages)). |
| `working-directory` | `.` | Directory of the project; every command runs in it. |
| `env` | `""` | Newline list of `KEY=VALUE` environment variables set in every job. |
| `source` | required | Space or newline separated paths coverage is measured over (`--cov`). |
| `unit` | `""` | pytest arguments of the unit tests. Empty: no unit tests. |
| `component` | `""` | pytest arguments of the component tests. |
| `integration` | `""` | pytest arguments of the integration tests. |
| `lint` | `ruff check` and `ruff format --check` | One `name: command` per line; empty skips lint. ruff (pinned) is installed when a check uses it and it isn't installed. |
| `forbid-hosts` | `""` | Newline list of host names (subdomains included) no tracked file may mention, checked in the lint job even when `lint` is empty; an entry with a slash is a repository path (see [Forbidden hosts](#forbidden-hosts)). Empty: no check. |
| `forbid-hosts-allow` | `""` | Newline list of path globs, relative to the repository root, of files that may mention them. |
| `ha-validate` | `false` | Run hassfest and the HACS validation on the repository root. |
| `dependency-review` | `true` | Review dependency changes on pull requests. |
| `image-context` | `""` | Build context of a Docker image, relative to `working-directory`, built with a layer cache before each level's tests and loaded as `image-tag` (see [Images and kept files](#images-and-kept-files)). Empty: no image. |
| `image-file`, `image-target`, `image-build-args` | `""` | Dockerfile (default `<image-context>/Dockerfile`), stage, and newline `KEY=VALUE` build arguments. |
| `image-tag` | `ci-image` | Name the image is loaded under (`CI_IMAGE`) and the key of its cache. |
| `artifacts` | `""` | Paths or globs, relative to `working-directory`, each level job uploads as `files-<id>` when its tests end, also on failure. Empty: nothing. |
| `download-artifacts` | `""` | Newline list of names (`*` and `?` allowed) of artifacts of this run each level job downloads before its setup, merged into `$CI_INPUTS_DIR` (see [Passing files to a level](#passing-files-to-a-level)). Empty: none. |
| `combine-levels` | `""` | Two or more of `lint unit component integration`, space separated, that share one job (see [Several levels in one job](#several-levels-in-one-job)). Empty: one job each. |
| `blackhole-hosts` | `""` | Newline list of full host names the lint and level jobs, and the image builds and containers they start, cannot reach, for an outage drill (see [blackhole-hosts](#blackhole-hosts)). Refused unless the run is manual or scheduled. Empty: none. |
| `runs-on` | `ubuntu-latest` | Runner label of the lint and level jobs, such as `ubuntu-24.04-arm`. |
| `pip-cache` | `false` | Keep pip's downloads in a cache only the default branch saves (see [Caches](#caches)). Needs `pip-cache-paths`. |
| `pip-cache-paths` | `""` | Newline list of globs, relative to the workspace, of the lock or requirements files: the cache's key. |
| `workflow-policy` | `false` | Also run [workflow-policy](#workflow-policy) in the lint job. |
| `timeout-minutes` | `30` | Timeout of each job. |

Output: `test-levels`, the levels the call runs, comma separated (such as `unit,,integration`). The
report fails a level the call lists but that left no test results. node.yml, gradle.yml and cpp.yml
have the same output.

### node.yml

Same jobs for npm projects (no HA validation). Caller permissions: `contents: read`.

| Input | Default | Description |
| --- | --- | --- |
| `name` | `""` | As in python.yml. |
| `node-version` | `24` | Node.js version for actions/setup-node. |
| `install` | `npm ci` | Install command. |
| `apt-packages`, `working-directory`, `env` | | As in python.yml. |
| `unit`, `component`, `integration` | `""` | Shell command of each level (see [Test commands](#test-commands-per-tool)). Empty: no such level. |
| `lint` | `lint: npm run lint` | One `name: command` per line; empty skips lint. |
| `forbid-hosts`, `forbid-hosts-allow` | `""` | As in python.yml. |
| `dependency-review` | `true` | As in python.yml. |
| `image-context`, `image-file`, `image-tag`, `image-target`, `image-build-args`, `artifacts` | | As in python.yml. |
| `timeout-minutes` | `30` | Timeout of each job. |

### gradle.yml

Same jobs for Gradle and Android projects. Caller permissions: `contents: read`.

| Input | Default | Description |
| --- | --- | --- |
| `name` | `""` | As in python.yml. |
| `java-version` | `21` | Java version (Temurin). |
| `android-sdk-packages` | `""` | Space or newline separated sdkmanager packages, such as `platforms;android-36 build-tools;36.0.0`. Set: every job sets up the Android SDK. `platform-tools` is not added for you. |
| `apt-packages`, `env` | | As in python.yml. |
| `working-directory` | `.` | Directory of the Gradle build (where `gradlew` is). |
| `unit`, `component`, `integration` | `""` | Gradle tasks of each level, run as `./gradlew <tasks> --continue`. Include the coverage report task. |
| `coverage` | JaCoCo, Kover and AGP report globs | Newline list of globs, relative to `working-directory`, of the coverage XML files to keep. |
| `lint` | `android lint: ./gradlew lint` | One `name: command` per line; empty skips lint. |
| `forbid-hosts`, `forbid-hosts-allow` | `""` | As in python.yml. |
| `dependency-review` | `true` | As in python.yml. |
| `image-context`, `image-file`, `image-tag`, `image-target`, `image-build-args`, `artifacts` | | As in python.yml. |
| `timeout-minutes` | `45` | Timeout of each job. |

Gradle's cache is written only by pushes to the default branch; other runs read it.

### cpp.yml

Lint and one job per test level for projects that build in a container image, such as C++/Qt
with CMake and CTest (see [CTest and gcovr](#ctest-and-gcovr-cppyml)). Every job runs, in order:
`bootstrap` (in a container only), the checkout, `git config --global --add safe.directory` on the
workspace (in a container only: it belongs to the runner's user, so git would refuse it), `env`,
`setup` (or the job's own `setup-<job>`), then the lint checks or the level's command through
`test-level`. There is no dependency review: GitHub's dependency graph does not read CMake or apt
dependencies. Caller permissions: `contents: read`.

| Input | Default | Description |
| --- | --- | --- |
| `name` | `""` | As in python.yml. |
| `container` | `""` | Image every job runs in, pinned by digest (`ubuntu:24.04@sha256:<digest>`); an image without `@sha256:` is refused (its jobs fail to pull it). Empty: the jobs run on the runner and `bootstrap` is skipped. |
| `bootstrap` | installs `ca-certificates`, `git` and `python3` with apt, through `ci-install` | Shell command (`sh`) run in the container before the checkout, as the image's user (root for most images). It must leave `git` (so the checkout is a repository), `python3` (for the shared actions) and `bash`. [`ci-install`](#install-packages) is there already: `ci-install git python3 bash` on Fedora or Alpine. The default suits Debian and Ubuntu images. |
| `setup` | `""` | Shell command run after the checkout in every job, such as installing the build dependencies. Runs as root in a container. Packages are best installed with [`ci-install`](#install-packages), which every job has. |
| `setup-lint`, `setup-unit`, `setup-component`, `setup-integration` | `""` | Replaces `setup` in that job when not empty. |
| `working-directory`, `env` | | As in python.yml. |
| `unit`, `component`, `integration` | `""` | Shell command of each level (see [Test commands](#test-commands-per-tool)). Empty: no such level. |
| `expected-unit`, `expected-component`, `expected-integration` | `""` | Newline list of test names that must appear in that level's results (`test-level`'s `expected`), so a test that skips itself fails the level. |
| `lint` | `""` | One `name: command` per line; empty skips lint. |
| `forbid-hosts`, `forbid-hosts-allow` | `""` | As in python.yml. |
| `artifacts` | `""` | As in python.yml. There is no image input: the jobs run in a container, which has no docker. |
| `download-artifacts` | `""` | Newline list of names (`*` and `?` allowed) of artifacts of this run each level job downloads before its setup, merged into `$CI_INPUTS_DIR` (see [Passing files to a level](#passing-files-to-a-level)). Empty: none. |
| `combine-levels` | `""` | Two or more of `unit component integration`, space separated, that share one job (see [Several levels in one job](#several-levels-in-one-job)). Empty: one job each. |
| `setup-combined` | `""` | Replaces `setup` in the job of `combine-levels` when not empty; the `setup-<level>` inputs are not used there. |
| `blackhole-hosts` | `""` | Newline list of full host names the lint and level jobs, and the image builds and containers they start, cannot reach, for an outage drill (see [blackhole-hosts](#blackhole-hosts)). Refused unless the run is manual or scheduled. Empty: none. |
| `runs-on` | `ubuntu-latest` | Runner label of every job, such as `ubuntu-24.04-arm`. |
| `cache-paths` | `""` | Newline list of directories or files, relative to the workspace or starting with `$RUNNER_TEMP/`, each level job keeps between runs (see [Caches](#caches)). The first is a directory. Empty: no cache. |
| `cache-key`, `cache-key-suffix` | `""` | First and last part of its key. `cache-key` is needed with `cache-paths`. |
| `cache-key-files`, `cache-key-commands` | `""` | Newline lists of globs whose content, and of commands whose output, is part of the key (also of `compiler-cache`'s). A glob without a file and a failing command are errors. |
| `cache-restore-prefix` | `false` | Also restore the newest entry that differs in `cache-key-suffix` only. |
| `cache-save` | `default-branch` | Who saves: `default-branch`, `never` or `always`. |
| `compiler-cache` | `""` | `ccache`: CMake compiles through ccache in the level commands. Empty: no compiler cache. |
| `workflow-policy` | `false` | Also run [workflow-policy](#workflow-policy) in the lint job. |
| `timeout-minutes` | `30` | Timeout of each job. |

```yaml
  ci:
    permissions:
      contents: read
    uses: shreyasajj/ci/.github/workflows/cpp.yml@latest
    with:
      container: ubuntu:24.04@sha256:<digest>
      setup: sh ci/setup.sh test
      setup-lint: sh ci/setup.sh lint
      lint: |
        clang-format: git ls-files '*.cpp' '*.h' | xargs clang-format --dry-run --Werror
      unit: sh ci/run-level.sh unit
      component: sh ci/run-level.sh component
      integration: sh ci/run-level.sh integration
```

The checks are then `ci / lint`, `ci / unit` and so on. A second call (another Qt version, a
second project in the repository) needs a job id and `name` of its own, such as `qt-release`.

### report.yml

The job `CI passed`: tables and gates. Call it from a job named `report` with `if: always()` and
`needs` on every CI job. Caller permissions: `contents: read`, `actions: read`.

| Input | Default | Description |
| --- | --- | --- |
| `needs` | required | `${{ toJSON(needs) }}`. |
| `gates` | `""` | Lines such as `combined=100` or `unit=90`. |
| `title` | `Tests and coverage` | Heading of the report. |
| `strict-results` | `false` | Also fail a level run whose command succeeded without reporting a single test, and a test listed in `expected-<level>` (test-level's `expected`) that was only skipped. Without it such a run counts as passed with 0 tests. |
| `required-results` | `""` | Newline list of test artifact names (`ci-tests-<level>-<id>`) that must be in the run and hold a test case (see [The report job](#the-report-job)). |

### next-version.yml

Release step 1. Caller permissions: `contents: read`.

| Input | Default | Description |
| --- | --- | --- |
| `initial-version` | `0.1.0` | Version of the first release, when no `vX.Y.Z` tag exists. |

| Output | Description |
| --- | --- |
| `release` | `"true"` when there are commits since the latest tag, else `"false"`. |
| `version` | The next version (`MAJOR.MINOR.PATCH`). |
| `tag` | `v<version>`. |
| `notes` | Release notes in Markdown. |

### publish.yml

Release step 3: tag and GitHub release with the run's `release-*` artifacts. Call it only when
`release == 'true'`. Caller permissions: `contents: write`.

| Input | Default | Description |
| --- | --- | --- |
| `version`, `tag`, `notes` | required | From next-version.yml. |
| `files` | `release/**/*` | Newline list of globs of the files to attach; each `release-*` artifact is downloaded into `release/<artifact>/`. A glob that matches nothing is skipped. |
| `move-major-tag` | `false` | Also move `v<major>` to the released commit. |
| `move-latest-tag` | `false` | Also move `latest` to the released commit, for callers that use `@latest`. |

### dependabot-automerge.yml

Call it from `on: pull_request` (never `pull_request_target`). Caller permissions:
`contents: read`, `pull-requests: read`. No inputs.

| Secret | Description |
| --- | --- |
| `app-id` | ID (or client ID) of the GitHub App. Optional: without it the job warns and enables nothing. |
| `app-private-key` | Private key of the GitHub App. |

### codeql.yml

CodeQL for every public repository, one job per language. Default setup must be off (see
[Security](#security)). Caller permissions: `contents: read`, `security-events: write`,
`actions: read`.

| Input | Default | Description |
| --- | --- | --- |
| `languages` | required | JSON list, such as `["python", "actions"]`. |
| `build-mode` | `""` | For compiled languages (c-cpp, csharp, go, java-kotlin, swift): `none`, `autobuild` or `manual`. Empty: `manual` when `build-command` is set, else `autobuild`. Interpreted languages always use `none`. `none` skips Kotlin sources (warning) and is refused for go and swift. |
| `build-command` | `""` | Shell command that builds the compiled languages in `manual` mode. |
| `java-version` | `21` | Java version for java-kotlin builds. |
| `android-sdk-packages` | `""` | Android SDK packages for java-kotlin builds. |
| `queries` | `security-extended` | CodeQL query suite. An explicit `""` selects CodeQL's default suite, the one default setup runs; leaving the input out runs `security-extended`, which has more queries. |

### codeql-fix-prs.yml

Call it on a schedule and on demand. Caller permissions: `contents: read`. Secrets `app-id` and
`app-private-key` as for dependabot-automerge.yml (Actions secrets); without them it warns and
does nothing. The App token gets contents, pull requests, issues, security events and workflows
write.

### secret-scan.yml

gitleaks over the whole git history, with redacted findings listed (rule, file, line, commit) in
the summary. A `.gitleaks.toml` or `.gitleaksignore` in the repository is honoured. Caller
permissions: `contents: read`. No inputs.

## Action reference

Composite actions, for hand-written jobs: `uses: shreyasajj/ci/actions/<name>@latest`.

### test-level

Runs one test level and uploads its artifacts ([contract](#the-test-level-contract)).

| Input | Default | Description |
| --- | --- | --- |
| `level` | required | `unit`, `component` or `integration`. |
| `command` | required | Shell command (bash, `-eo pipefail`); sees `CI_RESULTS_DIR` and `CI_COVERAGE_DIR`. |
| `id` | the job's id | Distinguishes several runs of one level; matrix legs must pass distinct ids. |
| `results` | `$CI_RESULTS_DIR/**/*.xml` | Glob of the JUnit files to keep. |
| `coverage` | `*.xml`, `*.info` and `lcov*` under `$CI_COVERAGE_DIR` | Newline list of globs of the coverage files to keep. |
| `working-directory` | `.` | Directory the command runs in and the globs are relative to. |
| `expected` | `""` | Newline list of test names that must appear in the results; a missing one is a failed row. |
| `artifacts` | `""` | Newline list of paths or globs, relative to `working-directory` (`!` excludes), uploaded as `files-<id>` when the tests end, also when they fail. |
| `isolate` | `false` | `true`: run the command apart from the other levels of the job ([what that means](#several-levels-in-one-job)). |

The log also names the runner's processors and memory.

### combine-levels

Checks the `combine-levels` input for the language workflows: inputs `levels`, `allowed` and
`configured` (the names whose command is not empty), all required.

### cache-key, cache-restore, cache-save, compiler-cache

What the [cache inputs](#caches) run, for hand-written test jobs. `cache-restore` computes the key
(`cache-key` does only that), restores the entry and checks it; its outputs `key`, `paths` and
`ingredients` go to `cache-save` after the work, when its output `save` is `"true"`. `compiler-cache`
sets ccache up and has the same outputs; run `ccache --evict-older-than 7d` before `cache-save`, or
the entry grows with every save.

| Input | Default | Description |
| --- | --- | --- |
| `name`, `paths` | required (`compiler-cache`: only `name`, optional) | As `cache-key` and `cache-paths` of cpp.yml. |
| `slot` | `""` | Which of several jobs with the same ingredients this is: each saves entries of its own, and with `restore-prefix` one without any starts from the newest of the others. |
| `key-files`, `key-commands`, `suffix`, `restore-prefix`, `save` | as in cpp.yml | As the `cache-` inputs of cpp.yml. `compiler-cache` has no `suffix` and `restore-prefix`: it uses the commit and always takes the newest entry. |
| `working-directory`, `container` | `.`, `""` | Directory the commands run in; image of the job, part of the key. |

### workflow-policy

Fails when a workflow of the repository breaks one of these rules. Needs a checkout and `python3`.
Input `directory` (default `.github/workflows`).

The required report:

- A workflow with a job `report` has no `paths` or `paths-ignore` on `push` or `pull_request`: when it
  doesn't start, the required check never comes.
- `report` has `if: always()` and nothing else, and needs every job of its file that runs tests (a call
  of a language workflow, or a job with `test-level`, also in a workflow of the repository it calls).
  Jobs after the report are left out.
- No job the report needs, directly or through others, has `continue-on-error` or `|| true`. For a
  step that may fail, say what happens then: `if ! command; then echo "…"; fi`.

Releases and [caches](#caches):

- `release-*` artifacts are uploaded by the job `build` only, or by a workflow of the repository that
  only `build` calls. A job limited by its `if:` to another event than `publish` (such as a trial of
  the release build with `if: github.event_name == 'workflow_dispatch'`, when releases come from
  `push`) may too, because no run has both.
- A release job uses no cache, no compiler cache and no artifact that is not a release job's own.
  Release jobs are `build`, `package`, `publish`, any job that uploads `release-*`, and the jobs of
  the repository's workflows that these call.
- No `actions/cache` and no `cache:` of a setup action, which save on every ref; `actions/cache/save`
  only with an `if:` on the default branch; no `cache-save: always`.
- No `pull_request_target` and no `workflow_run` trigger.

It reads the files as text and knows the usual block layout; a job it cannot read fails. It doesn't
look into scripts.

### blackhole-hosts

What the `blackhole-hosts` input of cpp.yml and python.yml runs, for hand-written jobs: points hosts at
an address nothing answers on for the rest of the job, to show in an outage drill that it works without
them. Input `hosts`: newline list of full names; subdomains are other hosts, because a hosts file has no
wildcards. Refused unless the run is manual or scheduled. Needs root or `sudo`.

On a Linux runner it covers the image builds and containers of the job too, with nothing to pass to
them: `docker build` with BuildKit and with the legacy builder, buildx builders in a container,
`docker run`, `docker compose`, service containers, and what a test starts itself, also with a DNS server
or a network of its own. Every DNS query of a container goes to the runner's systemd-resolved, which
knows the hosts file and answers at once that the host has no address. The step tries this out and fails
when it does not work. The log has one line for each of the three: the job, builds, containers.

Not covered:

- In a job with `container:`, containers that this container starts through the runner's Docker. The
  job's container itself is cut off, and there the action needs only `sh`.
- A program that knows the host's address without asking, or asks over HTTPS or TLS.
- What is there already: a layer or image from a cache. During a drill, python.yml builds the image of
  `image-context` without its cache; turn off other caches in the drill.

A DNS server that a test runs in a container gets no answers from servers outside, only the runner's.

### change-plan

The platforms a change is tested on (see [Testing on several platforms](#testing-on-several-platforms)).
Needs a checkout and Python 3.11 or later; a missing base commit is fetched, which in a private
repository needs `fetch-depth: 0` instead. The plan is kept as an artifact.

| Input | Default | Description |
| --- | --- | --- |
| `targets` | required | The platform matrix, relative to the workspace. |
| `rules` | `.github/ci-plan.toml` | The rules. When the change made them unreadable, those of the base commit, with every platform of `tiers.pr`. |
| `mode` | `auto` | `auto`, `expand` (all of `tiers.pr`) or `none` (only `force`). |
| `force` | `""` | Space-separated ids of targets to add, with every test selected. |
| `check` | `"false"` | `"true"` also fails when a tracked file belongs to no class. |
| `result-name` | `ci-tests-integration-platform-{id}-integration` | Test artifact each platform's job leaves: this one for `name: platform-<id>` and the integration level. |
| `artifact` | `ci-plan` | Name of the artifact with `ci-plan.json`. |

Outputs: `matrix` (`id`, `platform`, `image`, `runs-on`, `method`, `select` and `reason` of each job),
`legs` (how many; GitHub refuses an empty matrix, so the job needs an `if` on it),
`required-results` and `classes`.

### rotation

Tests on many platforms in turn (see [Testing on several platforms](#testing-on-several-platforms)).
Needs a checkout, Python 3.11 or later and `actions: read`.

| Input | Default | Description |
| --- | --- | --- |
| `command` | required | `select`: the targets whose turn it is. `record`: keep the results of this run and list every target. `check`: whether `max-legs` is enough, if it runs every night and every test passes; for lint. |
| `targets` | required | The platform matrix. A target that can run needs `interval_days` and `max_age_days`. |
| `max-legs` | `12` | The most targets of one run. |
| `target` | `""` | `select`: only this one, whenever it last ran. |
| `planned` | `""` | `record`: the `matrix` output of `select`. A target of it without results counts as failed. |
| `result-name` | as change-plan | Test artifact each target's job leaves. |

Order: first what has not passed for `max_age_days`, then what never ran, then the most overdue. A
target that left the matrix is listed once more as `retired`. A test can say what it tested in a JUnit
property `versions`. When GitHub doesn't answer, the run fails rather than counting everything as never
run. Outputs of `select`: those of change-plan without `classes`, with an empty `select`, and `source`
(`state`, `results` or `none`: what the last tests are known from) with `state-run`, the id of the run
whose state it is.

### level-image

Builds a Docker image with a GitHub Actions layer cache and loads it into the runner's docker
([Images and kept files](#images-and-kept-files)); the rest of the job sees its name as `CI_IMAGE`.
Needs no permission beyond the job's.

| Input | Default | Description |
| --- | --- | --- |
| `context` | required | Build context, relative to `working-directory`. |
| `file` | `""` | Dockerfile; empty: `<context>/Dockerfile`. |
| `tag` | `ci-image` | Name the image is loaded under; must be a valid Docker image name. |
| `target`, `build-args` | `""` | Stage to build; newline `KEY=VALUE` build arguments. |
| `working-directory` | `.` | Directory `context` and `file` are relative to. |
| `cache-scope` | `level-image-<tag>` | Scope of the cache entries. |
| `no-cache` | `"false"` | `"true"` builds every layer anew and neither reads nor writes the cache, for an outage drill. |

### run-checks

Runs named checks and writes the lint table.

| Input | Default | Description |
| --- | --- | --- |
| `checks` | required | One `name: command` per line; blank lines and `#` lines are ignored. |
| `title` | `Lint` | Heading of the table. |
| `working-directory` | `.` | Directory the checks run in. |

### forbid-hosts

Fails when a tracked file mentions a host that must not be depended on; what the `forbid-hosts`
input of the language workflows runs ([Forbidden hosts](#forbidden-hosts)). Needs a checkout and
`python3`. Outside a git repository it scans every file of the directory.

| Input | Default | Description |
| --- | --- | --- |
| `hosts` | required | Newline list of host names, or repository paths (with a slash). |
| `allow` | `""` | Newline list of path globs, relative to `working-directory`, of files that may mention them. One that matches no file is a warning. |
| `title` | `Forbidden hosts` | Heading of the table. |
| `working-directory` | `.` | Directory whose files are scanned. |

### elf-floor

Fails when a built program or library would not load on the oldest system it is meant for, because
it needs a newer glibc, libstdc++ or Qt than that system has. It reads each ELF file's required
symbol versions (`.gnu.version_r`) and libraries (`DT_NEEDED`) itself, for any architecture, so it
needs only `python3`, no binutils. The job summary lists the newest version each file needs.

| Input | Default | Description |
| --- | --- | --- |
| `paths` | required | Newline list of files, directories, archives (tar, zip, `.pyz`, `.whl`) or globs, relative to the workspace. Archives inside directories and archives are searched too. |
| `glibc` | `""` | Newest `GLIBC_` version allowed, such as `2.39`. |
| `glibcxx` | `""` | Newest `GLIBCXX_` version allowed, such as `3.4.33`. From `3.4.21` on, `CXXABI_` is held to the version released with it. |
| `qt` | `""` | Newest `Qt_` version allowed, such as `6.8`. |
| `forbid-qt-private` | `false` | `true`: also fail on Qt's private ABI (`Qt_6_PRIVATE_API`), which works only with the Qt it was built with. |
| `allow-qt-private` | `""` | Newline list of (mangled) symbols that may still come from it, with `forbid-qt-private: true`. The failure names the others. |
| `allow-needed` | `""` | Newline list of the sonames, or globs, that files may need. |
| `title` | `ELF floor` | Heading of the table. |

An empty limit is not checked, but at least one must be set. Versions compare numerically (2.4 is
older than 2.39), and weak version references count like any other. A version without a known number, such as `GLIBC_PRIVATE`, fails when its library
has a limit. An entry of `paths` with no ELF file in it fails, so a missing artifact never passes,
and so do a damaged ELF file or archive and a package it can't look inside (`.deb`, `.rpm`, `.zst`,
`.7z`, AppImage, snap, flatpak). Object files, static programs and separate debug files need nothing
and pass.

```yaml
      - uses: shreyasajj/ci/actions/elf-floor@latest
        with:
          paths: dist/*.tar.gz
          glibc: "2.39"      # Ubuntu 24.04
          glibcxx: "3.4.33"
          qt: "6.8"
          forbid-qt-private: "true"
```

### report

What `report.yml` runs; inputs `title`, `gates`, `needs` (default `{}`), `strict-results`
(default `false`) and `required-results` as in report.yml. Needs
`actions: read` to list and download the run's artifacts. It lists them through the REST API,
takes each name from the latest attempt (see [Re-runs](#the-report-job)), and downloads each
through the REST API into `<dir>/<artifact>/`, checking it against the listed digest.
download-artifact is not used: even by id it keeps only the highest id of each name, which drops
a re-run's artifact when its id is lower. An artifact it picked whose folder is missing after the
download fails the report.

### install-packages

A package manager can wait for a slow or silent mirror until the job's limit cancels the job: dnf, for
one, stays with a mirror that sends 1000 bytes a second. This action goes on to the next mirror and
ends before the job does, with a message. It uses the package manager the system has (dnf5, apt, apk,
pacman, zypper or xbps) and needs only `sh`, so it works as the first step of a job, before the
checkout, in a container that has neither git nor Python. Installing needs root or `sudo`; without
packages the step needs neither.

| Input | Default | Description |
| --- | --- | --- |
| `packages` | `""` | Space or newline separated packages, by the names this system gives them. Empty: only leave `ci-install`. |
| `timeout-minutes` | `""` | The job's `timeout-minutes`, from which the limits below follow. Empty: not known, so each installation has 25 minutes for its downloads and 3 more. |
| `download-seconds`, `install-seconds` | `""` | The time for the downloads and for the installation of these packages, if less is left. |
| `missing-index` | `fail` | What an index is that apt cannot load from two mirrors. `fail`: an error, also with Ubuntu 20.04's apt, which has no such option itself. `accept`: a warning that names it. |

It leaves the command `ci-install PACKAGE...` on `PATH` for the steps after it, in `$RUNNER_TEMP`. Call
it without `sudo`, which would not find it: it calls `sudo` itself. Every job of
cpp.yml (before `bootstrap`), python.yml, node.yml and gradle.yml has it, so a set-up script can use it
in place of `dnf install`, `apt-get update && apt-get install` and the others:

```yaml
    with:
      container: fedora:45@sha256:<digest>
      bootstrap: ci-install git python3 bash
      setup: ci-install gcc-c++ cmake ninja-build ccache
```

In a job of your own, it is the first step:

```yaml
    container: fedora:45@sha256:<digest>
    steps:
      - uses: shreyasajj/ci/actions/install-packages@latest
        with:
          packages: git python3 bash
      - uses: actions/checkout@<sha> # v7.0.1
```

A script that starts a container of its own mounts the command there:
`--volume "$(command -v ci-install):/usr/local/bin/ci-install:ro"`. Nobody tells it there how long the job
is; `--env CI_JOB_MINUTES=<minutes>` says how much of the job is left.

What it does:

- **Four attempts**, each at the next mirror. After two, no mirror is fast enough, so the last two take
  a slow one. Packages that are complete stay for the next attempt, and a download that arrives at more
  than 200 KiB/s goes on.
- **Downloads first, then the installation**, as two commands, so that no limit stops a package manager
  half way. Downloads end 5 minutes before the job does, or after three quarters of the time that is
  left if that is earlier; an installation 2 minutes before, or after nine tenths.
- **It fails** when a package cannot be downloaded or installed, with the package manager's own exit
  status (1 after a time limit), and lists the mirrors it gave up and why. What is not the fault of a
  mirror does not change the mirror: a package that does not exist fails at once, unless an index did not
  arrive that might have it, and so does everything else with apt, such as packages that conflict.
- Recommended and weak packages are not installed.

| | Slow mirror | Silent mirror | Documented in |
| --- | --- | --- | --- |
| dnf | `minrate` 200 KiB/s for `timeout` 10 s | the same | [dnf5.conf(5)](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html) |
| zypper | `download.min_download_speed` 200 KiB/s for `download.min_download_speed_time` 10 s | the same, `download.connect_timeout` 10 s | [zypp.conf(5)](https://github.com/openSUSE/libzypp/blob/master/zypp/doc/zypp.conf.5.txt) |
| apt | no such setting: an attempt ends after 2 minutes | `Acquire::http::Timeout` 10 s for each file, then the next of a `mirror+file:` list | [apt-transport-http(1)](https://manpages.debian.org/unstable/apt/apt-transport-http.1.en.html), [apt-transport-mirror(1)](https://manpages.debian.org/unstable/apt/apt-transport-mirror.1.en.html) |
| apk | no such setting: 2 minutes | `timeout` 10 s | [apk(8)](https://gitlab.alpinelinux.org/alpine/apk-tools/-/blob/master/doc/apk.8.scd) |
| pacman | no such setting: 2 minutes | fixed, 1 byte/s for 10 s, then the next `Server` | [pacman.conf(5)](https://man.archlinux.org/man/pacman.conf.5) |
| xbps | no such setting: 2 minutes | no such setting either | [xbps-install(1)](https://man.voidlinux.org/xbps-install.1) |

It leaves no change on the system: sources and settings are afterwards what they were. While it runs, apt
gets a copy of the sources in which Ubuntu's and Debian's own addresses are a list of three mirrors, once
the first one has failed (on the runner its own list, in another order). The next call goes on with the
mirror the last one ended with. The indexes it loaded stay, so a later `apt-get install` needs no update.
Chimera Linux has one mirror, which is asked again. dnf 4 does not read the settings, so there only the
time limits work.

### python-setup, node-setup, gradle-setup, job-env

The set-up steps of the language workflows, for hand-written jobs. `job-env` sets `env` lines and
installs `apt-packages`; the others run it first and pass it their `timeout-minutes` too: give the
job's own, from which the limits follow.

| Action | Inputs (defaults) | Does |
| --- | --- | --- |
| `job-env` | `env`, `apt-packages`, `timeout-minutes` | Sets `KEY=VALUE` lines for the rest of the job; installs apt packages and leaves `ci-install` ([install-packages](#install-packages)). |
| `python-setup` | `python-version` (`3.13`), `apt-packages`, `env`, `install`, `working-directory` (`.`), `coverage-source`, `pip-cache` (`false`), `pip-cache-paths` | Sets up Python and runs `install`, with pip's downloads [cached](#caches) if asked; with `coverage-source`, installs pytest-cov when missing (pinned in `requirements-cov.txt`) and outputs `cov-args` (`--cov=<path>` per path). |
| `node-setup` | `node-version` (`24`), `apt-packages`, `env`, `install` (`npm ci`), `working-directory` (`.`) | Sets up Node.js (no package cache) and runs `install`. |
| `gradle-setup` | `java-version` (`21`), `android-sdk-packages`, `apt-packages`, `env` | Sets up Temurin, the Android SDK when packages are given, and Gradle with a cache written only on the default branch. |

### ha-validate

hassfest and the HACS validation (category integration, brands check skipped, no pull request
comments) on the repository root; check out at the workspace root first. No inputs. Both run as
container images pinned by digest; the comment in `action.yml` says how to refresh them (Dependabot
doesn't track them).

### ha-package

Zips the single integration under `<root>/custom_components` with `version` stamped into its
`manifest.json` and uploads it as the `release-ha-zip` artifact. The zip is named by `hacs.json`'s
`filename` when set.

| Input | Default | Description |
| --- | --- | --- |
| `version` | required | Version to stamp. |
| `root` | `.` | Directory holding `custom_components` (and `hacs.json`). |

Output: `zip`, the path of the zip.

### next-version, publish-release

What next-version.yml and publish.yml run. `next-version` needs a full clone (`fetch-depth: 0`).
`publish-release` has the inputs of publish.yml plus `token` (default `github.token`, needs
contents write) and the output `published` (`"false"` when a newer commit is on the default branch).

### release-artifacts

What `publish-release` uses to download the run's `release-*` artifacts into `<path>/<artifact>/`
(input `path`, default `release`), for one artifact as for several. Listing the artifacts to
download them by id, as the report does, needs `actions: read`, which publish jobs are not given;
so it uploads a `release-ci-layout-marker` artifact (kept one day) to make download-artifact see at
least two, then removes it and fails on any file or folder outside a `release-*` folder.
The run's artifact list can lag behind an upload, and download-artifact then fails or quietly
finds fewer artifacts, even none. The marker is uploaded last, so a download without it is
incomplete: it is tried up to three times (after 15 and 45 seconds), starting clean each time,
and the job fails if the marker is still missing, rather than publish a release without its files.
download-artifact keeps only the highest id of each name, and ids do not follow the attempts, so
two `release-*` artifacts of one name (a re-run `build` that uploads without `overwrite: true`)
can publish the earlier attempt's file; the marker itself is uploaded with `overwrite: true`.

## Developing this repository

```
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest --cov --cov-branch          # 100% line and branch coverage of scripts/
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/actionlint
.venv/bin/zizmor --min-severity medium .github actions
python3 scripts/check_pins.py .github/workflows actions
.venv/bin/actionlint templates/callers/*.yml
.venv/bin/zizmor --config .github/zizmor-templates.yml --min-severity medium templates/callers/*.yml
python3 scripts/check_pins.py --allow-ref shreyasajj/ci@latest templates/callers
```

`requirements-dev.txt` is generated from `requirements-dev.in` on Linux with the CI's Python:

```
docker run --rm -v "$PWD":/w -w /w python:3.13 bash -c "pip install -U pip-tools && pip-compile \
  --allow-unsafe --generate-hashes --strip-extras --output-file=requirements-dev.txt requirements-dev.in"
```

`scripts/` is standard-library Python (3.12 or later). Third-party actions are pinned to a full
commit SHA with the version in a comment and must run on node24 (or be composite or Docker);
`check_pins.py --online` also checks the runtime. The caller templates use this repository at
`@latest`: `--allow-ref shreyasajj/ci@latest` and `.github/zizmor-templates.yml` accept that one
ref and still require a SHA for every other action. This repository's own `ci.yml` runs all of the
above, the example projects in `examples/` through each language workflow, and the report with
`combined=100`. `examples/cpp` runs through cpp.yml twice: in a bare `ubuntu:24.04` container (lint,
unit and integration, with `setup`, `setup-lint` and `env`), and on the runner (lint only, which
checks that it is not in a container). `selftest-level-extras.yml` runs on pull requests: it
builds `examples/image` twice in a fresh cache scope on two runners and checks the second got the
first one's layer, calls node.yml with every image input and `artifacts` and once without them,
keeps files from a level that fails on purpose, and checks exactly the expected `files-*`
artifacts exist. `selftest-results.yml` runs on pull requests: files passed from one call to the
next, and reports that must pass or fail for `required-results`. `selftest-platforms.yml` runs on pull requests: it plans the pull
request with `examples/platforms`, tests on what it planned, and does one round of the rotation;
started by hand on the default branch, the rotation must go on from its own state.
`selftest-single.yml` runs on pull requests with only the Python example's unit
level, so its report has exactly one test and one coverage artifact, and checks the
`release-artifacts` download with one release artifact and with two (it publishes nothing).
`selftest-install.yml` runs on pull requests: `install-packages` on each system it knows and on the
runners, and, with `examples/mirrors`, from mirrors that are slow, silent or without an index.
`selftest-guards.yml` runs on pull requests: `forbid-hosts` and `elf-floor` on files that must fail
and files that must pass, a python.yml call whose lint job runs only the guard, and the ELF parser
against `readelf` and `nm` on the runner's libraries, and `workflow-policy` on this repository, where
two selftests break a rule on purpose. It also cuts a host off on
every runner image and checks with `examples/blackhole/reach.sh` that no process, build or container
reaches it while another host still answers, and that an empty `blackhole-hosts` changes nothing. Started
by hand, it does the same through cpp.yml and python.yml; a pull request must refuse the input. `selftest-part2.yml` runs on pull requests: the
C++ and Python examples with `combine-levels`, where one level looks for what the other left behind,
and a level after a failed one. `selftest-cache.yml` runs on pull requests: caches saved and restored
under names of that run only, a compiler cache whose second build must be all hits, and what must be
refused. `tests/test_workflow_inputs.py` compares every input, job and step
with those of v1.9.0, because callers follow `latest`: extend its snapshot, never change it to fit.
`codeql-self.yml` runs CodeQL on this repository through its own `codeql.yml`.
Commit messages follow Conventional Commits: they decide the next version. See `AGENTS.md`.
