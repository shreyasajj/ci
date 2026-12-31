import itertools
import json
import runpy
import subprocess
from pathlib import Path

import change_plan
import pytest
from change_plan import RulesError, changed_paths, classify, main, make_plan, parse_rules
from platform_targets import parse_targets

FIXTURES = Path(__file__).parent / "fixtures/change_plan"
RULES_TEXT = (FIXTURES / "ci-plan.toml").read_text("utf-8")
TARGETS_TEXT = (FIXTURES / "matrix.json").read_text("utf-8")
TARGETS = parse_targets(TARGETS_TEXT)
RULES = parse_rules(RULES_TEXT, TARGETS)
TIER = ["fedora-45-kde", "ubuntu-24.04-sdk", "alpine-3.25", "unknown-fedora"]
ALL = ("integrity", "services", "invalid-checksums", "truncated-download", "missed-night")
EVERYTHING = {name: set(ALL) for name in TIER}
INTEGRITY = {"integrity", "invalid-checksums", "truncated-download"}
FETCH = {"fedora-45-kde": INTEGRITY, "alpine-3.25": INTEGRITY}


def plan(paths, mode="auto", force=(), rules=RULES):
    return make_plan(rules, TARGETS, paths, mode, force)


def legs(found):
    return {leg.target.id: set(leg.select) for leg in found.legs}


@pytest.mark.parametrize(
    ("paths", "classes", "expected"),
    [
        (["docs/updates.md", "README.md"], ["docs"], {}),
        (["src/bigscreen_suite/fetch.py"], ["fetch"], FETCH),
        (
            ["src/bigscreen_suite/services/supervisor.py"],
            ["services"],
            {"fedora-45-kde": {"services"}, "alpine-3.25": {"services", "missed-night"}},
        ),
        (["src/bigscreen_suite/probe.py"], ["shared"], EVERYTHING),
        (["tests/platforms/images/fedora.Dockerfile"], ["toolchain"], EVERYTHING),
        (["packaging/build_release.py"], ["packaging"], EVERYTHING),
        ([".github/workflows/ci.yml"], ["ci"], EVERYTHING),
        ([".github/ci-plan.toml"], ["ci"], EVERYTHING),
        (["somewhere/new.xyz"], ["unknown"], EVERYTHING),
        (["docs/a.md", "src/bigscreen_suite/fetch.py"], ["docs", "fetch"], FETCH),
        # A rename is given by both names.
        (["docs/a.md", "src/bigscreen_suite/a.py"], ["docs", "unknown"], EVERYTHING),
        ([], [], EVERYTHING),
        (None, [], EVERYTHING),
    ],
)
def test_the_table_of_the_design(paths, classes, expected):
    found = plan(paths)
    assert found.classes == classes
    assert legs(found) == expected


def test_a_path_takes_every_class_that_matches():
    assert classify(RULES, "packaging/README.md") == ["docs", "packaging"]
    assert classify(RULES, "LICENSE") == ["docs"] and classify(RULES, "src/LICENSE") == ["unknown"]
    assert legs(plan(["packaging/README.md"])) == EVERYTHING


def test_force_adds_a_target_with_everything_selected():
    assert legs(plan(["docs/a.md"], force=["alpine-3.25"])) == {"alpine-3.25": set(ALL)}
    assert legs(plan(["src/bigscreen_suite/fetch.py"], force=["alpine-3.25"])) == FETCH | {
        "alpine-3.25": set(ALL)
    }
    # Also a target the tier does not hold.
    assert legs(plan(None, mode="none", force=["debian-arm64"])) == {"debian-arm64": set(ALL)}
    with pytest.raises(RulesError, match="'nowhere' is not"):
        plan([], force=["nowhere"])
    with pytest.raises(RulesError, match="neon cannot run: the owner"):
        plan([], force=["neon"])


def test_modes():
    assert legs(plan(["docs/a.md"], mode="expand")) == EVERYTHING
    assert legs(plan(["packaging/x"], mode="none")) == {}


def test_reasons_name_no_path():
    """The reason is part of the matrix, which a caller may use in a command."""
    path = "somewhere/$(touch x)"
    found = plan([path])
    assert all(path not in leg.reason for leg in found.legs)
    assert found.legs[0].reason == "expanded: class unknown"
    assert plan(None).legs[0].reason == "expanded: the changed files are not known"
    assert plan([]).legs[0].reason == "expanded: no file changed"
    assert plan(["get.sh"]).legs[0].reason == "integrity"
    assert plan(["docs/a.md"], mode="expand").legs[0].reason == "expanded: mode"


SAMPLES = [
    "docs/a.md",
    "get.sh",
    "src/bigscreen_suite/services/a.py",
    "src/bigscreen_suite/state.py",
    "versions.toml",
    "new",
]


def test_the_order_of_the_paths_does_not_matter():
    for paths in itertools.permutations(SAMPLES[:4]):
        assert plan(list(paths)).legs == plan(SAMPLES[:4]).legs


# The first target that would do for both needs is not the first for either.
PREFERENCES = """schema = 1
[classes.one]
paths = ["one"]
capabilities = ["one"]
[classes.two]
paths = ["two"]
capabilities = ["two"]
[capabilities.one]
needs = [{ tags = ["rpm"], select = "one" }]
[capabilities.two]
needs = [{ tags = ["glibc"], select = "two" }, { tags = ["deb"], select = "two" }]
[tiers]
pr = ["alpine-3.25", "unknown-fedora", "ubuntu-24.04-sdk", "fedora-45-kde"]
"""


@pytest.mark.parametrize("rules", [RULES, parse_rules(PREFERENCES, TARGETS)])
def test_another_changed_path_never_removes_anything(rules):
    for size in range(1, 4):
        for paths in itertools.combinations([*SAMPLES, "one", "two"], size):
            before = legs(plan(list(paths), rules=rules))
            for path in [*SAMPLES, "one", "two"]:
                after = legs(plan([*paths, path], rules=rules))
                assert all(select <= after.get(target, set()) for target, select in before.items())


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("schema = 1", "schema = 2", "schema"),
        ("[tiers]\npr = [", '[tiers]\npr = ["nowhere", ', "'nowhere' is not"),
        ("[tiers]\npr = [", '[tiers]\npr = ["neon", ', "neon cannot run"),
        ("[tiers]\npr = [", '[tiers]\npr = ["alpine-3.25", ', "more than once"),
        ("[tiers]\n", "[tiers]\nnightly = []\n", "tiers"),
        ("[tiers]\npr", "[tiers]\nnightly", "tiers"),
        ('capabilities = ["integrity"]', 'capabilities = ["other"]', "capability 'other'"),
        ('capabilities = ["integrity"]', "capabilities = []", "class fetch"),
        ('capabilities = ["integrity"]', 'plan = "all"', "class fetch"),
        ('capabilities = ["integrity"]', 'capabilities = ["integrity"]\nplan = "none"', "class fetch"),
        ('capabilities = ["integrity"]', 'capability = ["integrity"]', "class fetch"),
        ('paths = ["docs/**", "**/*.md", "LICENSE"]\n', "", "class docs"),
        ('paths = ["docs/**", "**/*.md", "LICENSE"]', 'paths = "docs/**"', "class docs"),
        ('[classes.unknown]\nplan = "expand"', '[classes.unknown]\nplan = "none"', "class unknown"),
        ('[classes.unknown]\nplan = "expand"', '[classes.unknown]\npaths = ["x"]', "class unknown"),
        ("[classes.docs]", "[classes.'do cs']", "'do cs'"),
        ("[classes.docs]", "[clases.docs]", "clases"),
        ("[capabilities.integrity]", "[capabilities.'in tegrity']", "'in tegrity'"),
        ('tags = ["no-systemd"]', 'tags = ["openrc"]', "services-supervisor.*openrc"),
        ('tags = ["no-systemd"]', "tags = []", "services-supervisor"),
        ('tags = ["no-systemd"], select = "services"', 'tags = ["musl"]', "services-supervisor"),
        ('select = "services"', 'select = "ser vices"', "ser vices"),
        ('negative = ["missed-night"]', 'negative = "missed-night"', "services-supervisor"),
        ('negative = ["missed-night"]', 'negatives = ["missed-night"]', "services-supervisor"),
        ('needs = [{ tags = ["systemd"], select = "services" }]', "needs = []", "services-systemd"),
        ('needs = [{ tags = ["systemd"], select = "services" }]', "needs = [1]", "services-systemd"),
    ],
)
def test_wrong_rules_are_an_error(old, new, message):
    assert old in RULES_TEXT
    with pytest.raises(RulesError, match=message):
        parse_rules(RULES_TEXT.replace(old, new, 1), TARGETS)


@pytest.mark.parametrize(
    "text", ["schema = 1\n[tiers]\npr = ['alpine-3.25']", "schema = 1\nclasses = 1\n[tiers]\npr = []"]
)
def test_rules_without_their_parts(text):
    with pytest.raises(RulesError):
        parse_rules(text, TARGETS)


def test_one_target_for_several_needs():
    text = RULES_TEXT.replace('tags = ["musl", "busybox"]', 'tags = ["rpm"]')
    found = plan(["get.sh"], rules=parse_rules(text, TARGETS))
    assert legs(found) == {"fedora-45-kde": INTEGRITY}
    assert found.legs[0].reason == "integrity"


def test_unknown_needs_no_entry():
    rules = parse_rules(RULES_TEXT.replace('[classes.unknown]\nplan = "expand"', ""), TARGETS)
    assert legs(plan(["new"], rules=rules)) == EVERYTHING


# The command, in a real repository.


def git(root, *args):
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    return subprocess.run(command, cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root, files):
    for name, text in files.items():
        path = root / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "x")
    return git(root, "rev-parse", "HEAD")


RULES_PATH, TARGETS_PATH = ".github/ci-plan.toml", "tests/platforms/matrix.json"


@pytest.fixture
def repository(tmp_path, monkeypatch):
    root = tmp_path / "repository"
    root.mkdir()
    git(root, "init", "-q")
    commit(
        root,
        {
            RULES_PATH: RULES_TEXT,
            TARGETS_PATH: TARGETS_TEXT,
            "docs/a.md": "a\nb\nc\n",
            "packaging/x": "x",
            "get.sh": "x",
        },
    )
    monkeypatch.chdir(root)
    for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.setenv(name, str(tmp_path / name))
    return root


def run(root, base, *args):
    out = root.parent / "GITHUB_OUTPUT"
    out.write_text("")
    (root.parent / "GITHUB_STEP_SUMMARY").write_text("")
    plan_file = root.parent / "ci-plan.json"
    plan_file.unlink(missing_ok=True)
    status = main(
        ["--rules", RULES_PATH, "--targets", TARGETS_PATH, f"--base={base}", "--plan", str(plan_file), *args]
    )
    return status, json.loads(plan_file.read_text()) if plan_file.exists() else None


def planned(found):
    return [leg["id"] for leg in found["matrix"]["include"]]


def test_command(repository):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {"get.sh": "y", "docs/a|b.md": "x"})
    status, found = run(repository, base)
    assert status == 0
    assert planned(found) == ["fedora-45-kde", "alpine-3.25"]
    assert found["paths"] == {"docs/a|b.md": ["docs"], "get.sh": ["fetch"]}
    out = (repository.parent / "GITHUB_OUTPUT").read_text()
    assert "legs=2\n" in out and "classes=docs fetch\n" in out
    assert 'matrix={"include":[{"id":"fedora-45-kde",' in out
    assert (
        "\nci-tests-integration-platform-fedora-45-kde-integration\nci-tests-integration-platform-alpine"
        in out
    )
    summary = (repository.parent / "GITHUB_STEP_SUMMARY").read_text()
    assert "| docs/a\\|b.md | docs | – | – |" in summary
    assert "| get.sh | fetch | integrity | fedora-45-kde, alpine-3.25 |" in summary
    assert "| fedora-45-kde | integrity invalid-checksums truncated-download | integrity |" in summary


def test_command_without_legs(repository):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {"docs/a.md": "new"})
    status, found = run(repository, base)
    assert (status, planned(found)) == (0, [])
    assert "No platform leg is needed." in (repository.parent / "GITHUB_STEP_SUMMARY").read_text()


@pytest.mark.parametrize(
    "change",
    [
        {"docs/a.md": None, "src/a.py": "a\nb\nc\n"},  # git calls it a rename
        {"packaging/x": None},
        {},
        {
            RULES_PATH: RULES_TEXT.replace('paths = [".github/**"', 'paths = ["x"').replace(
                '"docs/**"', '"**"'
            )
        },
        {TARGETS_PATH: TARGETS_TEXT + "\n", RULES_PATH: RULES_TEXT.replace('"docs/**"', '"**"')},
    ],
)
def test_command_expands(repository, change):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, change)
    status, found = run(repository, base)
    assert (status, planned(found)) == (0, TIER)


def test_the_summary_says_that_the_rules_changed(repository):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {RULES_PATH: RULES_TEXT + "\n"})
    _, found = run(repository, base)
    reason = "expanded: the rules or the platform matrix changed"
    assert found["expanded"] == found["matrix"]["include"][0]["reason"] == reason


def test_the_summary_without_a_plan_names_no_platform(repository):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {"get.sh": "y"})
    run(repository, base, "--mode", "none")
    assert "| get.sh | fetch | integrity | – |" in (repository.parent / "GITHUB_STEP_SUMMARY").read_text()


@pytest.mark.parametrize("base", ["", "0" * 40, "1" * 40, "--output=x"])
def test_command_without_a_base(repository, base, capsys):
    status, found = run(repository, base)
    assert (status, planned(found)) == (0, TIER)
    assert "changed files are not known" in capsys.readouterr().out


@pytest.mark.parametrize("name", [RULES_PATH, TARGETS_PATH])
@pytest.mark.parametrize("text", ["{", None])
def test_unreadable_rules_fall_back_to_those_of_the_base(repository, name, text, capsys):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {name: text})
    status, found = run(repository, base)
    assert (status, planned(found)) == (0, TIER)
    assert "::warning::" in capsys.readouterr().out


def test_unreadable_rules_without_a_base_fail(repository, capsys):
    commit(repository, {RULES_PATH: "{"})
    assert run(repository, "") == (1, None)
    assert "::error::" in capsys.readouterr().err
    assert run(repository, git(repository, "rev-parse", "HEAD")) == (1, None)


def test_a_wrong_rule_fails_the_command(repository, capsys):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {RULES_PATH: RULES_TEXT.replace("no-systemd", "openrc")})
    assert run(repository, base) == (1, None)
    assert "::error::" in capsys.readouterr().err


def test_the_base_is_fetched_when_it_is_missing(repository, tmp_path, monkeypatch):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {"docs/a.md": "new"})
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth=1", f"file://{repository}", str(shallow))
    git(repository, "config", "uploadpack.allowAnySHA1InWant", "true")
    monkeypatch.chdir(shallow)
    assert changed_paths(base) == ["docs/a.md"]
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"


def test_the_rules_of_a_missing_base_are_fetched(repository, tmp_path, monkeypatch):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {RULES_PATH: "{"})
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth=1", f"file://{repository}", str(shallow))
    git(repository, "config", "uploadpack.allowAnySHA1InWant", "true")
    monkeypatch.chdir(shallow)
    status, found = run(shallow, base)
    assert (status, planned(found)) == (0, TIER)


def test_a_full_clone_stays_one(repository, tmp_path, monkeypatch):
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", f"file://{repository}", str(clone))
    git(repository, "config", "uploadpack.allowAnySHA1InWant", "true")
    lost = commit(repository, {"get.sh": "z"})
    git(repository, "reset", "-q", "--hard", "HEAD~1")
    monkeypatch.chdir(clone)
    assert changed_paths(lost) == ["get.sh"]
    assert git(clone, "rev-parse", "--is-shallow-repository") == "false"


def test_check(repository, capsys):
    base = git(repository, "rev-parse", "HEAD")
    assert run(repository, base, "--check")[0] == 0
    commit(repository, {"new/a": "x", "new/b": "x"})
    assert run(repository, base, "--check") == (1, None)
    assert "new/a, new/b" in capsys.readouterr().err


def test_force_and_mode_of_the_command(repository):
    base = git(repository, "rev-parse", "HEAD")
    status, found = run(repository, base, "--mode", "none", "--force", " alpine-3.25  debian-arm64 ")
    assert (status, planned(found)) == (0, ["alpine-3.25", "debian-arm64"])
    with pytest.raises(SystemExit):
        run(repository, base, "--mode", "less")


def test_long_lists_are_cut(repository):
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {f"docs/{n}.md": "x" for n in range(150)})
    run(repository, base)
    assert "50 more changed files" in (repository.parent / "GITHUB_STEP_SUMMARY").read_text()


def test_script_entry_point(repository, monkeypatch):
    monkeypatch.setattr("sys.argv", ["change_plan.py", "--rules", "x", "--targets", "y"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(change_plan.__file__, run_name="__main__")
    assert exit_info.value.code == 1
