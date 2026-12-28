"""
This Listener simply prints to stdout / the terminal or a file.
"""

import logging
import sys
from io import TextIOWrapper
from typing import Any, TextIO

from ..message import Message
from ..typechecking import StringPathLike
from .generic import TextIOMessageWriter

log = logging.getLogger("can.io.printer")


class Printer(TextIOMessageWriter):
    """
    The Printer class is a subclass of :class:`~can.Listener` which simply prints
    any messages it receives to the terminal (stdout). A message is turned into a
    string using :meth:`~can.Message.__str__`.

    :attr write_to_file: `True` if this instance prints to a file instead of
                         standard out
    """

    def __init__(
        self,
        file: StringPathLike | TextIO | TextIOWrapper | None = None,
        append: bool = False,
        **kwargs: Any,
    ) -> None:
        """
        :param file: An optional path-like object or a file-like object to "print"
                     to instead of writing to standard out (stdout). If ``None``,
                     the current :data:`sys.stdout` is used.
                     If this is a file-like object, it has to be opened in text
                     write mode, not binary write mode.
        :param append: If set to `True` messages, are appended to the file,
                       else the file is truncated
        """
        # resolve stdout at call time, so a redirected sys.stdout is used and not closed
        if file is None:
            file = sys.stdout
        self.write_to_file = file is not sys.stdout
        super().__init__(file, mode="a" if append else "w", **kwargs)

    def on_message_received(self, msg: Message) -> None:
        self.file.write(str(msg) + "\n")

    def file_size(self) -> int:
        """Return an estimate of the current file size in bytes."""
        if self.write_to_file:
            return self.file.tell()
        return 0

    def stop(self) -> None:
        if self.write_to_file:
            super().stop()
