"""The documentation's commands, tables, and links match the application."""

import os
import re
import unittest
from pathlib import Path

from support import AppTestCase, busy

from ctrfcat.rfcat_map import COMMANDS
from ctrfcat.simulator import Gate, Sensor

ROOT = Path(__file__).parents[1]
DOCUMENTS = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def headings(text: str) -> set[str]:
    """Return the anchors that GitHub makes of a document's headings."""
    text = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    return {
        re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        for title in re.findall(r"^#+ +(.+?) *$", text, re.MULTILINE)
    }


class ReadmeCommandTests(AppTestCase):
    """The examples work in the order they are printed."""

    def devices(self):
        """Both simulated transmitters, without long pauses."""
        return [busy(Gate), busy(Sensor)]

    async def test_every_example(self):
        """All blocks marked as text hold commands, which run in one session."""
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.directory)
        blocks = re.findall(r"^```text\n(.*?)^```", README, re.MULTILINE | re.DOTALL)
        commands = [line for block in blocks for line in block.splitlines()]
        self.assertGreater(len(commands), 50)
        for text in commands:
            text = re.sub(r"^dongle start$", "dongle start sim", text)
            text = re.sub(r"--duration \d+", "--duration 1", text)
            with self.subTest(command=text):
                await self.run_command(text)
                if text == "radio listen":
                    await self.until("^ +1 .* rx ")
                    await self.run_command("radio stop")
                await self.idle()
        self.assertNotIn("nothing received", self.shown)


class DocumentTests(unittest.TestCase):
    """What the documents say about the code and about each other."""

    def test_rfcat_table(self):
        """The table for RfCat users agrees with the rfcat command."""
        rows = re.findall(r"^\| `.*?d\.(\w+)\(.*?` \| `(.+?)` \|$", README, re.M)
        self.assertGreater(len(rows), 8)
        for method, text in rows:
            with self.subTest(method=method):
                self.assertTrue(text.startswith(COMMANDS[method]), COMMANDS[method])

    def test_links(self):
        """Links between documents lead to a file and to a heading in it."""
        for document in DOCUMENTS:
            text = document.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)\s]+)\)", text):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(document=document.name, target=target):
                    path, _, anchor = target.partition("#")
                    path = document.parent / path if path else document
                    self.assertTrue(path.exists())
                    if anchor:
                        self.assertIn(anchor, headings(path.read_text("utf-8")))


if __name__ == "__main__":
    unittest.main()
