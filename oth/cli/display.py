from datetime import datetime
from typing import List, Sequence


def local_time(moment: datetime) -> str:
    """A UTC timestamp as local time, to the second."""
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def format_table(headers: Sequence[str], rows: List[Sequence[str]]) -> str:
    widths: List[int] = [
        max(len(str(cell)) for cell in column) for column in zip(headers, *rows)
    ]

    def line(cells: Sequence[str]) -> str:
        return "  ".join(str(c).ljust(w) for c, w in zip(cells, widths)).rstrip()

    return "\n".join([line(headers)] + [line(row) for row in rows])
