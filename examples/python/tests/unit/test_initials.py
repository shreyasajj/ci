from example.text import initials


def test_initials():
    assert initials("ada king lovelace") == "AKL"
