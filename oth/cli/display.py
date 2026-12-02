import re
from datetime import datetime
from typing import List, Sequence

_ANSI = re.compile(r"\033\[[0-9;]*m")


def _visible_len(text: str) -> int:
    """Length of ``text`` as displayed, ignoring ANSI color codes."""
    return len(_ANSI.sub("", text))


def _ljust(text: str, width: int) -> str:
    return text + " " * (width - _visible_len(text))


def local_time(moment: datetime) -> str:
    """A UTC timestamp as local time, to the second."""
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def format_table(headers: Sequence[str], rows: List[Sequence[str]]) -> str:
    widths: List[int] = [
        max(_visible_len(str(cell)) for cell in column)
        for column in zip(headers, *rows)
    ]

    def line(cells: Sequence[str]) -> str:
        return "  ".join(_ljust(str(c), w) for c, w in zip(cells, widths)).rstrip()

    return "\n".join([line(headers)] + [line(row) for row in rows])
