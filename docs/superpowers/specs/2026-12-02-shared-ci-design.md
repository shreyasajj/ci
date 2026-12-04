# Shared CI building blocks: design

Status: for approval, 2026-12-02. Owner: shreyasajj. Reviewed once from a builder's point of view.

## Why

Fifteen active repositories each carry their own copies of the same workflows. A fix has to be
made a dozen times, and the copies have drifted: Dependabot auto-merge exists in five different
designs, releases are hand-rolled `gh release create` scripts in three styles, and only three
repositories pin actions to commits. Only the two flow repositories report anything on the run's
summary page.

The shared repository fixes this: a fix is made once and reaches every project when it upgrades,
and every project's summary page shows the same three things: a test results table, a lint
results table and a code coverage percentage.

## Goals

1. **One place for CI logic.** Projects call versioned building blocks instead of copying steps.
   A project's own workflow shrinks to its inputs and what is truly specific to it.
2. **The same reporting everywhere**, readable on pull requests from forks (no write permission
   needed):
   - a test table per test level (unit, component, integration): passed, failed and skipped per
     test file or program, failed and skipped tests with their messages, and test programs that
     crashed or left no results;
   - a lint table: one row per check, with the output of each failed check in a collapsible
     section; every check runs even when an earlier one failed;
   - coverage: the percentage per test level and **combined**, with a per-file breakdown in which
     source files no test touches count as 0% instead of being left out.
3. **A coverage standard of 100%, combined across all levels.** Each level's coverage is shown;
   only the combined figure is gated. The gate is opt-in per repository (`coverage-gate: 100`).
   Until a repository opts in, its summary shows its coverage marked "below standard" and the run
   does not fail. A repository may additionally gate a single level (e.g. `unit-coverage-gate`),
   but that is not part of the standard.
4. **Test levels are optional.** A repository declares the levels it has. A level it doesn't have
   is shown as "skipped" on the summary page and does not fail the run.
5. **master (the default branch) is production: every push to it that passes CI is released.**
   No release branch, no hand-made tags.
6. **Security for every repository:** Dependabot (version and security updates) with auto-merge,
   CodeQL, secret scanning with push protection, and automatic fix pull requests for CodeQL alerts
   through GitHub's free Autofix API.
7. **Versioned:** projects pin a release of the shared repository and upgrade through Dependabot
   pull requests, which auto-merge only when the project's CI passes on the new version.
8. **No mention of Claude, Claude Code or Anthropic anywhere** in any of the repositories: not in
   commits (no `Co-Authored-By` trailer), pull request descriptions, workflow files, docs or code.

## Non-goals

- A C++/CMake reusable workflow. None of the user's projects needs one beyond stremio-tv's Qt
  shell, whose tests run inside its own Docker image. The composite actions accept ctest JUnit
  and gcovr Cobertura output, so such a project can still use the reporting.
- Moving the repositories into an organisation (which would allow org-level required workflows
  and org secrets). They stay on the personal account.
- Rewriting git history to remove past mentions of Claude.
- Migrating every repository now. This project builds the shared repository and migrates **one
  pilot per language**; the rest follow later, one approval each.
- jclsn/flimmer's CI. It is the reference for the reporting but is not the user's repository.

## Anti-goals (it fails even if it technically works)

- A pull request from a fork can't show the reports, or needs a token with write access.
- AI-written code reaches master without a human approving it. CodeQL fix pull requests are
  **never** auto-merged.
- A project needs more lines of CI than it has today, or has to fight the shared workflow to do
  something specific (a database service, a second checkout, signing keys).
- The shared repository changes under a project without going through that project's CI
  (e.g. a moving tag instead of a pinned SHA).
- Coverage looks higher than it is because untested files are left out.
- A release is published from a commit whose CI failed.

## Constraints

- Reuse maintained tools where they fit; write our own only where nothing fits. Research on
  2026-12-02 found no existing project that covers build, test, coverage, lint and release across
  Python, JS/TS and Kotlin (MegaLinter and Trunk are lint only; Dagger and projen don't fit).
- Third-party actions are pinned to a full commit SHA with the version in a comment
  (`uses: owner/action@<sha> # v1.2.3`) and must declare `runs.using: node24` (or be composite or
  Docker). Node 20 is gone from GitHub runners.
- Reporting jobs have `contents: read` only.
- Each repository's own CLAUDE.md / AGENTS.md is followed when changing it. None of the fifteen
  has a CLAUDE.md today; couchside's `Agents.md` forbids mentioning Claude Code in PRs and commits.
- Nothing is pushed to, and no pull request is opened on, an existing repository without the
  user's approval for that repository. Creating the new shared repository is approved as part of
  this design.
- indian-social is a **private** repository on a personal account, so it can't use CodeQL code
  scanning, Copilot Autofix, GitHub secret scanning or dependency review, and rulesets with
  required checks need GitHub Pro. It gets secret scanning through gitleaks in CI and Dependabot;
  its auto-merge waits for CI with a `workflow_run` workflow instead of a required check. It is
  not a pilot; its details are settled when it migrates.

## Survey summary (what exists today)

| Repository | Stack | Tests today | Release today |
|---|---|---|---|
| guest-wifi-portal | Python (FastAPI), Docker | pytest | auto patch bump on master, multi-arch GHCR image |
| ha-guest-wifi-portal | HA integration | pytest-homeassistant-custom-component, hassfest, HACS | auto patch bump, manifest stamped, zip |
| couchside | Python, PySide6/QML, Flatpak | 4 pytest groups, ruff, qmllint, shellcheck | rolling `latest-build` signed Flatpak + Pages repo |
| bigscreen-bridge | Python | pytest (needs a checkout of ha-bigscreen-bridge), ruff, shellcheck | tag-triggered tarball + installer |
| ha-bigscreen-bridge | HA integration | hassfest, HACS only (tests live in bigscreen-bridge) | tag must match manifest |
| hearthline-ha | HA integration | pytest, unittest in tools/, HACS (no hassfest) | dispatch-only, zips |
| tvskinkodi | Kodi skin (XML) | none, no CI | none |
| MusicAssistantDesktopTv | Python, PySide6/QML | pytest | `build-N` / tags; PyInstaller, AppImage, Flatpak |
| flow-calander | Node (Express + React/Vite) | node --test + c8 (unit, component), Vitest, integration with Radicale, ESLint, CodeQL, Docker + Trivy | `v1.0.<run>` GHCR image + compose file |
| flow-calendar-app | Capacitor/Android + PWA | Vitest, Playwright, Gradle (Robolectric, JaCoCo, lint), emulator | `v1.0.<run>` APK + PWA zip |
| stremio-tv | Qt/C++ shell + JS UI | node --test, Qt tests in Docker, Playwright | tag-triggered Flatpak |
| indian-social (private) | NestJS/TypeScript | jest unit + e2e with PostGIS, `tsc --noEmit` | none |
| Trip-planner | Node | none, no CI | none |
| hearthline | Kotlin/Android (KMP modules) | Gradle unit (Robolectric), Android lint, OSV audit, CodeQL | none (local packaging) |
| theanchor | Kotlin/Android | Gradle unit (Robolectric) | rolling `build-N` signed APK |

Two reporting implementations exist and are the references for this design: Flimmer's
`tests/test-summary.py`, `tests/coverage-summary.py` and `.github/scripts/lint-summary.sh`
(shreyasajj/plasma-tv, branch `split/integration-tests`), and the flow repositories' identical
`.github/scripts/ci-report.mjs`.

## Approaches considered

- **A. Reusable workflows per language only.** Shortest callers (~15 lines), but a reusable
  workflow can't take a service container, job container or extra checkout as input, and half the
  projects need one of those. They'd need extra jobs anyway or the inputs list would keep growing.
- **B. Composite actions per step only.** Fits every project, but every repository still writes
  its own jobs, triggers, permissions and gate job, so it saves the least.
- **C. Both: composite actions do the work, thin reusable workflows compose them for the common
  case.** *Chosen.* A project that fits calls a workflow; a project with a database or a second
  checkout writes its own job and calls the same actions, so its summary page is the same. The
  optional test levels (each a command input that may be empty) are what made C the fit. Cost:
  two layers to maintain, but the workflow layer is thin.

## Design

### Repository

`shreyasajj/ci`, public (so private and public callers can use it; a personal account's
private repository can call workflows from a public one). *(Name is the designer's call.)*

```
actions/
  run-checks/        lint: runs named commands, records each outcome and log, writes the lint table
  test-level/        runs one test level's command, collects JUnit + coverage, uploads them
  report/            downloads all levels, writes test tables + coverage table, applies the gates
  ha-validate/       hassfest + HACS, pinned
  ha-package/        stamps the version into manifest.json and zips the integration
  next-version/      computes the next version and release notes from commits since the last tag
  publish-release/   tags and creates the GitHub release with assets
.github/workflows/
  python.yml         reusable: lint + levels + report (+ optional HA validation)
  node.yml           reusable: same for npm projects
  gradle.yml         reusable: same for Gradle/Android projects
  report.yml         reusable: the report + gate job every caller ends with (see below)
  next-version.yml   reusable: release step 1
  publish.yml        reusable: release step 3 (the caller's own build job runs between them)
  dependabot-automerge.yml   reusable
  codeql.yml         reusable advanced setup, for repos where default setup can't build
  codeql-fix-prs.yml reusable: Autofix API -> fix PRs (from hearthline's codeql_fix_prs.py)
  secret-scan.yml    reusable: gitleaks, for private repos without GitHub secret scanning
  ci.yml / release.yml of the shared repo itself (dogfooding)
scripts/             the Python reporting code behind the actions (stdlib only)
tests/               pytest suite for scripts/, with fixtures from every supported tool
templates/           dependabot.yml per stack, ruleset.json, caller examples
AGENTS.md            includes the no-Claude-mentions rule
```

Reusable workflows reference the actions with the self-repository syntax
(`uses: $/actions/report`, GitHub changelog 2026-07-21, runner >= 2.336.0; already used in
jurplel/install-qt-action v4.5.0), so a workflow always runs the actions from the same commit.
Pinning one release of the shared repository pins everything. *The plan's first task proves this
with a throwaway caller before anything is built on it. Fallback if it fails for reusable
workflows: each release rewrites the internal `uses:` refs to the release's own tag.*

### The test-level contract

Every test level, whether run by a shared workflow or by a project's own job, ends with the
`test-level` action, which uploads two artifacts named by convention:

- `ci-tests-<level>-<id>` (`<id>` is the job id or the action's `id` input): JUnit XML files
  (plus an optional list of the test programs that were expected to leave results, so crashed
  ones show up, as in Flimmer's `tests.json`);
- `ci-coverage-<level>-<id>`: the coverage report in the tool's native format: Cobertura XML
  (coverage.py `coverage xml`, gcovr, Vitest, c8, Jest), LCOV (Vitest, c8, Jest), or JaCoCo XML
  (Gradle). Istanbul JSON is not used: ReportGenerator has no JSON parser.

`<level>` is `unit`, `component` or `integration`. The `report` action, run once in a final job
that `needs` all level jobs, downloads every `ci-*` artifact present. That is the whole interface,
which is what lets a hand-written job (with a PostGIS service, say) take part in the same report.

A job inside a reusable workflow can't `needs` a job of the caller, so the report and gate are
**not** inside the language workflows. Every caller ends with the same job, named `report`, that
calls `report.yml` with `needs:` on all its other jobs, `if: always()`, and
`results: ${{ toJSON(needs) }}`. `report.yml` writes the tables, applies the coverage gates and
fails if any needed job failed or was cancelled. The required status check is therefore
`report / CI passed` in every repository. It costs each caller about six lines, and keeps one
gate name everywhere and hand-written jobs inside the report.

A repository with several languages (flow-calendar-app: JS + Kotlin; stremio-tv: JS + C++) gets
**one** combined coverage figure over all its source files; ReportGenerator merges the different
formats because each covers different files.

### Reporting

- **Tests:** our own script, generalised from Flimmer's `test-summary.py` (rows per test file or
  program, failed and skipped tests with messages, crashed and missing programs), with one section
  per level and "skipped: this repository has no <level> tests" for absent levels. Reason for our
  own: the maintained actions (test-summary/action, dorny/test-reporter, mikepenz/action-junit-report)
  report a single set of files and don't detect programs that left no results.
  *Builder: if one of them can be configured to give the per-level layout, prefer it.*
- **Coverage:** ReportGenerator (`danielpalme/ReportGenerator-GitHub-Action`, node24) reads all
  the formats above and **merges** reports at line level. It is run once per level and once over
  all levels to produce JSON summaries; our script, generalised from Flimmer's
  `coverage-summary.py`, renders the table (lines, functions, branches per level and combined,
  plus a collapsible per-file table) and applies the gate. Combined coverage is the merged
  line-level union, never an average of percentages.
- **Untested files count as 0%.** This depends on the tool, so each reusable workflow configures
  it and the docs say how for hand-written jobs: coverage.py `--source`, Vitest `coverage.all` /
  `include`, c8 `--all --include`, JaCoCo class directories, gcovr `--filter`.
- **Lint:** `run-checks` takes a list of `name: command` lines, runs every command even if an
  earlier one failed, keeps each log, writes the lint table generalised from `lint-summary.sh`
  (one row per check, failed output in `<details>`, first 300 lines), and fails at the end if any
  check failed. Each project keeps its own linters and versions (ruff, ESLint, `tsc --noEmit`,
  Android lint, qmllint, shellcheck). A repository with no linters gets a default per stack
  (ruff for Python, ESLint for JS/TS, Android lint for Gradle). MegaLinter is not used by default:
  its images are several GB and it would replace the projects' pinned linter setups.
- **Fork-safe:** reporting writes only to `$GITHUB_STEP_SUMMARY`, annotations and artifacts. No
  PR comments, no check runs. The flow repositories' sticky PR comment is therefore dropped; the
  summary page replaces it.

### Language workflows

Inputs common to `python.yml`, `node.yml` and `gradle.yml`:

- runtime version (`python-version`, `node-version`, `java-version`), install command;
- `unit`, `component`, `integration`: commands, each optional; each set level runs as its own job;
- `source`: the source paths coverage is measured over;
- `lint`: `name: command` lines for `run-checks` (default per stack if empty);
- `coverage-gate` (default none), optional per-level gates;
- `working-directory`, extra apt packages, and `timeout-minutes`.

`python.yml` adds `ha-validate: true` (runs the `ha-validate` action). `gradle.yml` sets up the
JDK, Android SDK packages (input) and Gradle with caching, and converts Kover output to JaCoCo
if needed.

The gate is the caller's `report` job, described under "The test-level contract".

### Release

Every push to the default branch releases, after CI passes on that same run:

1. `next-version` computes the version from the commits since the last `v*` tag: `feat:` ->
   minor, `!` or `BREAKING CHANGE` -> major, **anything else -> patch** (so every push releases,
   including Dependabot merges and commits without a conventional prefix). The first release
   continues from the repository's current version (manifest, package.json, Gradle `versionName`
   or latest tag) instead of restarting at 0.1.0. If HEAD is already tagged (a re-run), nothing
   is released. *Builder: prefer an existing tool (e.g. semantic-release in dry-run mode with a
   default patch rule) if it can do "always release, default patch" and output the version
   before publishing; otherwise a short script.*
2. The **project's own build job** uses that version to build its assets: HA zip (`ha-package`),
   Docker image (built and pushed to GHCR by the project's job), APK/AAB with `versionCode` from
   the run number and signing secrets, Flatpak bundle, tarball. It uploads them as `release-*`
   artifacts.
3. `publish-release` tags `vX.Y.Z`, writes notes grouped by commit type, and creates the GitHub
   release with the `release-*` artifacts attached (softprops/action-gh-release, node24).

Steps 1 and 3 are two separate reusable workflows (`next-version.yml`, `publish.yml`), called as
two caller jobs with the project's build job between them; a single reusable workflow can't
contain the caller's job. Only the release jobs get `contents: write` (and `packages: write`
where images are pushed).

**Ordering.** On pushes to the default branch the whole workflow (CI and release) runs in one
workflow-level concurrency group without cancelling the running run. GitHub keeps only the
newest pending run, so if three pushes land in quick succession the middle one is not released
separately; its changes are in the next release, because the version and notes cover every
commit since the last tag. "Every push releases" therefore means "master is always released",
never "a release per commit". Before tagging, `publish.yml` checks that the commit is still the
tip of the default branch and skips publishing if not (a newer run will release it), so an older
commit can never be tagged after a newer one. Pull-request runs use their own per-ref group and
cancel in progress as today.

**Versions are never committed back** to the repository: no bot push to master, no bypass, no
release loop. The version lives in the tag and is stamped into the built assets only:
- HA integrations: `ha-package` stamps `manifest.json` inside the zip. All three HA repositories
  use HACS `zip_release` (ha-bigscreen-bridge and hearthline-ha switch to it), so HACS installs
  the stamped zip, and the "tag must match manifest" checks are removed. The `manifest.json` in
  the repository keeps a placeholder version and a comment in AGENTS.md says so.
- npm: `npm version --no-git-tag-version` inside the build job; Gradle: `versionName` from an
  environment variable; Flatpak/PyInstaller: passed to the build.
- Android `versionCode` is derived from the version (`major*1_000_000 + minor*1_000 + patch`), not
  from `run_number`, which resets when a workflow is renamed. Each Android migration checks the
  new code is above the highest one already published (theanchor's current `build-N`
  releases use `run_number`) and starts the version high enough if not. APKs stay sideloaded
  from GitHub releases, as today.

Existing rolling releases (`latest-build`, `build-N`, `v1.0.<run>`) are replaced by semver
releases when each repository migrates.

### Merging as an app, so bot merges trigger workflows

A merge or push made with a workflow's `GITHUB_TOKEN` does not start other workflows. That is why
several repositories re-dispatch CI after bot merges and why hearthline runs `refresh-master`
hourly. With release-on-push this would mean bot merges never release.

The user creates **one GitHub App** on their account (contents, pull requests and workflows write;
installed on all repositories) and stores its ID and private key as secrets in each repository,
**both as Actions secrets and as Dependabot secrets** (workflows triggered by Dependabot only see
Dependabot secrets). Auto-merge and fix-PR creation use a token from
`actions/create-github-app-token`; merges then count as normal pushes and trigger CI and release.
The re-dispatch workarounds and `refresh-master` are removed. The shared repository includes a
script that sets these secrets on a list of repositories with `gh secret set`.

### Security

- **Dependabot:** each repository has a `dependabot.yml` (from `templates/`) covering its
  ecosystems and `github-actions`, weekly, grouped, with `commit-message.prefix: fix(deps)`.
  The `github-actions` ecosystem also upgrades the pinned shared-repository version.
- **Auto-merge:** `dependabot-automerge.yml` runs on Dependabot pull requests, reads the update
  type with `dependabot/fetch-metadata` (node24) and enables `gh pr merge --auto --squash` with
  the app token for **every** update type, majors included (user's decision). GitHub then merges
  only after the required `report / CI passed` check passes.
  Only pull requests opened by Dependabot are ever auto-merged; fix pull requests opened by the
  app are merged by the user, who is not their author and so can approve them.
- **Rulesets:** every repository gets the ruleset from `templates/ruleset.json` (the guest-wifi
  repositories' `ruleset-main.json`, generalised): required status check `report / CI passed`, no deletion,
  no force push, pull request required (no approvals), owner on the bypass list for emergencies.
  Without a required check, `--auto` would merge immediately.
- **CodeQL:** GitHub's default setup (no workflow file) for Python, JS/TS and GitHub Actions.
  The reusable `codeql.yml` (advanced setup, codeql-action v4) for languages default setup can't
  build: Kotlin/Android with a manual Gradle build, C++ for stremio-tv. Enabled through the API
  during each migration.
- **CodeQL fix pull requests:** `codeql-fix-prs.yml`, generalised from hearthline's
  `codeql_fix_prs.py`, runs daily on a schedule and on demand (default setup has no workflow file
  to chain from). For each open
  alert it asks GitHub's Autofix API for a fix and opens a `security/codeql-<n>-<sha>` pull
  request, or an issue when no fix is possible. It never checks out or runs the generated code,
  and these pull requests are **never auto-merged**. It replaces the flow repositories'
  `codeql-autofix.yml` (which ran `anthropics/claude-code-action`) and their `ANTHROPIC_API_KEY`
  secret. Copilot Autofix's suggestions on pull requests come automatically with CodeQL.
- **Secret scanning:** GitHub secret scanning with push protection, enabled through the API on
  the three repositories where it is off (bigscreen-bridge, ha-bigscreen-bridge, hearthline-ha).
  indian-social (private) uses `secret-scan.yml` (gitleaks) instead.
- **Dependency review** (`actions/dependency-review-action`) on pull requests in each language
  workflow.

### Versioning the shared repository

- It releases itself the same way: every push to its main branch that passes CI publishes
  `vX.Y.Z`. Releases stay editable (not immutable): recovering with "Re-run failed jobs" updates
  the existing release. A plain moving major tag (`v1`) is updated alongside; a breaking
  change to any input or artifact name bumps the major version.
- Callers pin `uses: shreyasajj/ci/.github/workflows/python.yml@<sha> # v1.2.3`; Dependabot's
  `github-actions` ecosystem proposes upgrades, which go through the caller's normal CI.
- The shared repository's own CI runs its Python tests with 100% combined coverage gated, runs
  its own reporting on itself, lints its workflows with actionlint and zizmor, and checks that
  every third-party `uses:` is SHA-pinned and node24 (a small script).
- Its own Dependabot keeps the pinned actions current.

### No mention of Claude

- The shared repository's `AGENTS.md` states the rule; every migrated repository gets the rule
  in its `AGENTS.md` (created if missing).
- Commits and pull requests in all repositories carry no `Co-Authored-By` trailer and no
  generated-by line.
- During migration: the flow repositories' Claude-based fixer and `ANTHROPIC_API_KEY` are removed;
  the `Co-Authored-By` instruction in MusicAssistantDesktopTv's `ralph/PROMPT.md` is removed;
  indian-social's and Trip-planner's `claude/...` default branches are renamed to `main` (with the
  user's approval for that repository).

### Pilots (one per language), each with the user's approval

- **Python:** ha-guest-wifi-portal. HA integration with tests, hassfest, HACS, Dependabot and an
  existing auto-release, so it exercises `python.yml`, `ha-validate`, `ha-package` and release.
- **JS/TS:** flow-calander. It has all three test levels, the existing reporter to compare
  against, and the Claude-based fixer to replace. Its Radicale integration job and Docker image
  stay as its own jobs calling the shared actions, which tests the hand-written path.
- **Kotlin:** theanchor. Gradle unit tests, signing secrets and a rolling release to convert;
  adds Android lint and JaCoCo, which it lacks today.

*(Pilot choice is the designer's call.)* Each pilot's coverage is reported; the 100% gate is
turned on only once that repository reaches it.

Each migration is a pull request on the pilot repository, opened only after the user approves it,
following that repository's AGENTS.md. It removes the workflows the shared repository replaces
and sets up the ruleset, secret scanning, CodeQL and the app secrets (settings changes are listed
in the pull request and applied after approval).

## Left to the builder

- Exact input names and defaults, and the internals of the scripts.
- Whether `report` uses an existing JUnit action or our script (criteria above).
- The version calculator (criteria above).
- Which exact pinned versions; all must be node24 and SHA-pinned.
- How the shared repository tests the workflows end to end (e.g. a `examples/` caller per stack
  run in the shared repository's own CI).

## Decisions made by the user (2026-12-02)

1. **Every change to master goes through a pull request.** The ruleset requires a pull request and
   the `report / CI passed` check. The user opens a pull request and enables auto-merge on it; it
   merges when CI passes. The user is on the ruleset's bypass list for emergencies only. No
   review approval is required (a solo owner can't approve their own pull requests).
2. **All Dependabot updates auto-merge, majors included**, once CI passes. This includes upgrades
   of the shared repository's own pin: a project upgrades through a Dependabot pull request that
   must pass the project's CI, with no manual step. A breaking shared release (new major) that
   fails a project's CI stays open as a failed pull request for the user to fix.
