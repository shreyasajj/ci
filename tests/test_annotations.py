from annotations import escape_data, escape_property, list_lines


def test_escapes():
    assert escape_data("50%\r\na:b,c") == "50%25%0D%0Aa:b,c"
    assert escape_property("50%\na:b,c") == "50%25%0Aa%3Ab%2Cc"


def test_list_lines_skips_blank_and_comment_lines():
    assert list_lines("\n  a \n# b\n\t\nc d\n") == ["a", "c d"]
