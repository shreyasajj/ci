import check_pins

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def test_tag_ref_rejected():
    assert check_pins.check_ref("actions/checkout@v7", "") is not None


def test_sha_without_version_comment_rejected():
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "") is not None
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "# latest") is not None


def test_sha_with_comment_ok():
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "# v7.0.1") is None
    assert check_pins.check_ref(f"hacs/action@{SHA}", "# main 2026-12-02") is None
    assert check_pins.check_ref(f"a/b/c@{SHA}", "# master 2026-12-02") is None


def test_local_and_self_refs_ok():
    assert check_pins.check_ref("./x", "") is None
    assert check_pins.check_ref("$/actions/report", "") is None
    assert check_pins.check_ref("docker://alpine@sha256:" + "a" * 64, "") is None
    assert check_pins.check_ref("docker://alpine:3", "") is not None


def test_short_sha_rejected():
    assert check_pins.check_ref("actions/checkout@3d3c42e", "# v7.0.1") is not None


def test_find_uses_forms():
    text = (
        "steps:\n"
        f"  - uses: actions/checkout@{SHA} # v7.0.1\n"
        f"    uses: 'actions/setup-python@{SHA}'  # v7.1.0\n"
        '  - uses: "./x"\n'
        "  - run: echo uses: nope\n"
    )
    assert check_pins.find_uses(text) == [
        (2, f"actions/checkout@{SHA}", "# v7.0.1"),
        (3, f"actions/setup-python@{SHA}", "# v7.1.0"),
        (4, "./x", ""),
    ]


def test_runtime_check_uses_gh(monkeypatch, tmp_path):
    calls = []

    def fake_gh(args):
        calls.append(args)
        return "name: x\nruns:\n  using: 'node20'\n  main: index.js\n"

    monkeypatch.setattr(check_pins, "_gh", fake_gh)
    assert check_pins.runtime("actions/checkout", SHA) == "node20"
    assert "contents/action.yml" in calls[0][1]
    assert check_pins.runtime("gradle/actions/setup-gradle", SHA) == "node20"
    assert "contents/setup-gradle/action.yml" in calls[1][1]

    f = tmp_path / "w.yml"
    f.write_text(f"- uses: actions/checkout@{SHA} # v7.0.1\n")
    problems = check_pins.check_files([f], online=True)
    assert len(problems) == 1 and "node20" in problems[0]
