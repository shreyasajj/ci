"""Small Markdown helpers shared by the report scripts."""

import re


def cell(text: str | None) -> str:
    """Make text safe for a single Markdown table cell."""
    if text is None:
        return ""
    collapsed = " ".join(text.split())
    return collapsed.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def code_block(text: str, max_lines: int = 300) -> str:
    """Fence text so its own backticks cannot close the block; cut long text with a note."""
    lines = text.split("\n")
    total = len(lines)
    runs = re.findall(r"`+", text)
    fence = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
    cut = total > max_lines
    body = "\n".join(lines[:max_lines] if cut else lines)
    block = f"{fence}\n{body}\n{fence}"
    if cut:
        block += f"\nThe first {max_lines} lines; the job log has all {total}."
    return block


def percent(covered: int, total: int) -> str:
    """Format covered/total as a percentage with one decimal; an en dash when total is 0."""
    if total == 0:
        return "–"
    return f"{covered / total * 100:.1f}%"


def cap_lines(lines: list[str], limit: int, note: str) -> list[str]:
    """Return the first limit lines, plus note when lines were cut."""
    if len(lines) <= limit:
        return list(lines)
    return [*lines[:limit], note]
