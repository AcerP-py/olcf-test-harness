"""Printing part of the output hub."""

import sys
from enum import Enum
from typing import Optional

from .terminal import is_terminal


# no StrEnum in Python 3.6
class PrintLevel(str, Enum):
    NOTSET = ""
    V = "V"
    VV = "VV"
    VVV = "VVV"


def to_print_level(name: str) -> PrintLevel:
    try:
        return PrintLevel(name.upper())
    except ValueError as err:
        raise ValueError(f"{name!r} is not a valid output level") from err


class Printer:
    """Prints to stdout, in color when it is a terminal."""

    def __init__(self, *args, output_level: str = "", **kwargs):
        super().__init__(*args, **kwargs)

        self._output_level: PrintLevel = PrintLevel.NOTSET
        self._configure_printing(output_level)

    def _configure_printing(self, output_level: Optional[str] = None) -> None:
        """An argument left as None keeps its current value."""
        if output_level is not None:
            self._output_level = to_print_level(output_level)

    @property
    def output_level(self) -> str:
        return self._output_level.value

    def _colorize_message(self, message: str) -> str:
        # Checked on every call because stdout can be redirected or replaced.
        return f"\033[1;34m{message}\033[0m" if is_terminal(sys.stdout) else message

    def print(self, message: str) -> None:
        print(self._colorize_message(message))

    def print_v(self, message: str) -> None:
        if self.output_level >= PrintLevel.V:
            print(self._colorize_message(message))

    def print_vv(self, message: str) -> None:
        if self.output_level >= PrintLevel.VV:
            print(self._colorize_message(message))

    def print_vvv(self, message: str) -> None:
        if self.output_level == PrintLevel.VVV:
            print(self._colorize_message(message))
