"""Write background text to the output window or to a command-line stream.

Commands return their results to ctui. Everything that arrives later, such as
received packets, comes through here. Text is collected for a moment before it is
shown, because replacing the window's content once per packet would make a busy
channel unusable.
"""

import asyncio
import shutil
import sys
from typing import TextIO

from prompt_toolkit.document import Document

from ctrfcat.formatting import DEFAULT_COLUMNS

FLUSH_DELAY = 0.05
# Everything received is also in the project, so the window keeps only what is
# useful for scrolling back. A browser gets the complete text on every change.
MAX_LINES = 3000
KEEP_LINES = 2500


class OutputPane:
    """Append text, or draw a live chart that later gives the old text back.

    stream is set while commands run from the command line. Without a stream or a
    window, text collects in the application's output_text, which tests read.
    """

    def __init__(self, app):
        """Attach to an application whose window may not exist yet."""
        self.app = app
        self.stream: TextIO | None = None
        self._pending: list[str] = []
        self._timer: asyncio.TimerHandle | None = None
        self._hidden: str | None = None
        self._frame = ""

    def start_stream(self, stream: TextIO | None) -> None:
        """Print from now on, to standard output unless told otherwise."""
        self.stream = stream or sys.stdout

    @property
    def field(self):
        """Return the output window's text area, or None without an interface."""
        layout = getattr(self.app, "layout", None)
        return layout.output_field if layout else None

    @property
    def columns(self) -> int:
        """Return how many characters fit on a line."""
        if self.stream is not None:
            if self.stream.isatty():
                return shutil.get_terminal_size((DEFAULT_COLUMNS, 24)).columns
            return DEFAULT_COLUMNS
        terminal = getattr(getattr(self.app, "app", None), "output", None)
        return terminal.get_size().columns if terminal else DEFAULT_COLUMNS

    @property
    def rows(self) -> int:
        """Return how many lines the output window shows."""
        terminal = getattr(getattr(self.app, "app", None), "output", None)
        return max(terminal.get_size().rows - 3, 10) if terminal else 30

    def refresh(self) -> None:
        """Redraw the interface, for example after the status bar changed."""
        runtime = getattr(self.app, "app", None)
        if runtime:
            runtime.invalidate()

    def append(self, text: str) -> None:
        """Add text at the end; the window follows within a moment."""
        if self.stream is not None:
            print(text, file=self.stream, flush=True)
            return
        self._pending.append(text)
        if self._timer is None:
            loop = asyncio.get_running_loop()
            self._timer = loop.call_later(FLUSH_DELAY, self.flush)

    def flush(self) -> None:
        """Show collected text now."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if not self._pending:
            return
        text, self._pending = "\n".join(self._pending), []
        if self._hidden is not None:
            self._hidden = self._joined(self._hidden, text)
            return
        field = self.field
        if field is None:
            self.app.output_text = self._joined(self.app.output_text, text)
            return
        document = field.buffer.document
        combined = self._joined(document.text, text)
        if document.cursor_position_row >= document.line_count - 1:
            self.app.layout.set_output(combined)
        else:
            # The user scrolled back. Keep the lines they are reading in place,
            # even when old lines are dropped from the beginning.
            dropped = len(document.text.rstrip()) + 1 + len(text) - len(combined)
            position = max(0, document.cursor_position - dropped)
            field.buffer.set_document(
                Document(combined, position), bypass_readonly=True
            )
        self.app.output_text = combined
        self.refresh()

    @staticmethod
    def _joined(current: str, text: str) -> str:
        """Return both texts, without the oldest lines once there are too many."""
        combined = f"{current.rstrip()}\n{text}" if current.strip() else text
        if combined.count("\n") > MAX_LINES:
            combined = "\n".join(combined.split("\n")[-KEEP_LINES:])
        return combined

    def draw(self, frame: str) -> None:
        """Show a chart in place of the text, which is kept for later."""
        if self.stream is not None:
            return
        self.flush()
        field = self.field
        if field is None:
            return
        if self._hidden is None:
            self._hidden = field.text
        elif field.text != self._frame:
            # A command added its result below the previous chart.
            added = field.text.removeprefix(self._frame).strip("\n")
            if added and field.text.startswith(self._frame):
                self._hidden = self._joined(self._hidden, added)
        self._frame = frame
        field.buffer.set_document(Document(frame, 0), bypass_readonly=True)
        self.refresh()

    def restore(self) -> None:
        """Bring back the text that a chart replaced."""
        if self._hidden is None:
            return
        self.draw(self._frame)
        text, self._hidden, self._frame = self._hidden, None, ""
        self.app.layout.set_output(text)
        self.app.output_text = text
        self.refresh()
