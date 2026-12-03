from markdown import cap_lines, cell, code_block, percent


def test_cell_escapes_pipe_and_html():
    assert cell("a | b\n<details>") == "a \\| b &lt;details&gt;"


def test_cell_none_is_empty():
    assert cell(None) == ""


def test_code_block_fence_longer_than_content():
    out = code_block("a\n```\nb")
    assert out.startswith("````\n")
    assert out.rstrip().endswith("````")


def test_code_block_cuts_and_notes():
    text = "\n".join(f"l{i}" for i in range(301))
    out = code_block(text, max_lines=300)
    assert "l299" in out
    assert "l300" not in out
    assert out.endswith("The first 300 lines; the job log has all 301.")


def test_code_block_short_has_no_note():
    assert code_block("x") == "```\nx\n```"


def test_percent():
    assert percent(7, 8) == "87.5%"
    assert percent(0, 0) == "–"
    assert percent(3, 3) == "100.0%"


def test_cap_lines():
    assert cap_lines(["a", "b", "c"], 2, "cut") == ["a", "b", "cut"]
    assert cap_lines(["a", "b"], 2, "cut") == ["a", "b"]
