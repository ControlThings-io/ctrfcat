"""Find the command that typed words mean, with abbreviations inside groups.

ctui completes abbreviated words by itself, but not below a group whose name is a
command of its own, such as radio. Those names open overview pages here, so this
module takes over: radio stat still means radio status.
"""

import re
from difflib import get_close_matches

from ctui import CommandNotFound
from ctui.commands import Commands

WORD = re.compile(r"\s*([a-z][a-z0-9_-]*)(?=\s|$)")


def resolve_command(commands: Commands, text: str):
    """Return a command and its argument text, completing abbreviated words.

    This stands in for Commands.resolve. An exact word always wins. A word that
    abbreviates several commands, or none where a command is required, raises
    CommandNotFound with the possible names.
    """
    names = [name.split() for name in (*commands.commands, *commands.aliases)]
    path: list[str] = []
    position = 0
    while match := WORD.match(text, position):
        depth, word = len(path), match[1]
        choices = {
            name[depth] for name in names if name[:depth] == path and len(name) > depth
        }
        found = [word] if word in choices else sorted(_starting(choices, word))
        if len(found) != 1:
            if not choices or _takes_arguments(commands, path):
                break
            _refuse(path, word, found, choices)
        path.append(found[0])
        position = match.end()
    item = commands.commands.get(" ".join(path)) or commands.aliases.get(" ".join(path))
    if item is None:
        # Let ctui explain incomplete commands and unusual input.
        return Commands.resolve(commands, text)
    rest = text[position:].strip()
    if re.match(r"-\.?\d", rest) and not _options(item):
        # A leading minus sign belongs to a number here, not to an option.
        rest = f"-- {rest}"
    return item, rest


def _starting(choices: set[str], word: str) -> list[str]:
    """Return the choices that word abbreviates."""
    return [choice for choice in choices if choice.startswith(word)]


def _options(item) -> set[str]:
    """Return the names of parameters that are options."""
    return {name for name, argument in item.arguments.items() if argument.flags}


def _takes_arguments(commands: Commands, path: list[str]) -> bool:
    """Return whether the words so far are a command that accepts more text."""
    item = commands.commands.get(" ".join(path))
    return item is not None and bool(item.parameters)


def _refuse(path: list[str], word: str, found: list[str], choices: set[str]) -> None:
    """Raise with the names that word could mean."""
    entered = " ".join([*path, word])
    if found:
        names = ", ".join(" ".join([*path, name]) for name in found)
        raise CommandNotFound(f"{entered} is ambiguous; it could be: {names}")
    if not path:
        close = get_close_matches(word, choices, 3)
        hint = f"Did you mean {' or '.join(close)}? " if close else ""
        raise CommandNotFound(f"Unknown command: {word}. {hint}Use help for a list")
    close = get_close_matches(word, choices, 3)
    names = ", ".join(close or sorted(choices))
    raise CommandNotFound(f"Unknown command: {entered}. Try {' '.join(path)}: {names}")
