"""Two small functions: the unit tests cover the first, the integration tests the second."""


def initials(name: str) -> str:
    """Return the upper-case initials of a name."""
    words = name.split()
    letters = [word[0] for word in words]
    return "".join(letters).upper()


def shout(text: str) -> str:
    """Return text in upper case with an exclamation mark."""
    stripped = text.strip()
    loud = stripped.upper()
    return f"{loud}!"
