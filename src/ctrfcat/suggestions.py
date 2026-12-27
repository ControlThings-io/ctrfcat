"""Completion helpers: finite options and suggestions for open-ended values.

Two rules hold throughout. Every suggestion carries a short explanation, and a
suggestion is only used when the user accepts it. The second rule matters for a
radio: ctui normally expands a unique prefix when a command is submitted, which
is fine for ask -> ASK_OOK but must never turn 48 into a longer payload that
happens to start the same way.
"""

import inspect
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ctui import Argument, CommandValidationError, CompletionItem, PathCompleter


@dataclass(frozen=True)
class Option:
    """One allowed choice: the word to type, the rflib value, and what it does."""

    name: str
    value: Any
    help: str


class Choice(str):
    """A value limited to a fixed list, usable as a command annotation.

    Subclasses define options and a label. Input is not case-sensitive, treats
    hyphens, slashes, and underscores alike, and accepts any of the prefixes that
    RfCat's own constant names use, such as MOD_ in MOD_ASK_OOK. With numeric set,
    the constant's number works as well.
    """

    label = "value"
    options: tuple[Option, ...] = ()
    prefixes: tuple[str, ...] = ()
    numeric = False
    option: Option

    def __new__(cls, text):
        """Return the canonical choice for text, or raise with all valid names."""
        option = cls.lookup(str(text))
        if option is None:
            names = ", ".join(item.name for item in cls.options)
            raise CommandValidationError(f"{cls.label} must be one of: {names}")
        instance = super().__new__(cls, option.name)
        instance.option = option
        return instance

    @property
    def value(self) -> Any:
        """Return the constant or setting this choice stands for."""
        return self.option.value

    @staticmethod
    def _key(text: str) -> str:
        """Return text without case or separator differences."""
        return text.strip().upper().translate(str.maketrans("-/ ", "___"))

    @classmethod
    def lookup(cls, text: str) -> Option | None:
        """Return the option matching text, or None."""
        key = cls._key(text)
        keys = {key, *(key.removeprefix(prefix) for prefix in cls.prefixes)}
        for option in cls.options:
            if cls._key(option.name) in keys:
                return option
        if cls.numeric:
            try:
                number = int(text, 0)
            except ValueError:
                return None
            return next((item for item in cls.options if item.value == number), None)
        return None

    @classmethod
    def named(cls, value: Any) -> str:
        """Return the name for a constant, or its hex value when unknown."""
        for option in cls.options:
            if option.value == value:
                return option.name
        return f"{value:#04x}" if isinstance(value, int) else str(value)

    @classmethod
    def describe(cls, value: Any) -> str:
        """Return the explanation for a constant, or an empty string."""
        return next((item.help for item in cls.options if item.value == value), "")

    @classmethod
    def complete(cls, context) -> list[CompletionItem]:
        """Suggest every option that starts with the partial word."""
        return matching(
            context.word, [CompletionItem(item.name, item.help) for item in cls.options]
        )

    @classmethod
    def argument(cls, help: str = "", flags: tuple[str, ...] = ()) -> Argument:
        """Return argument metadata that suggests this list of options."""
        # pylint: disable=redefined-builtin
        return Argument(help=help, completer=cls.complete, flags=flags)


class Suggestions(PathCompleter):  # pylint: disable=too-few-public-methods
    """Offer values without ever substituting them for submitted text.

    ctui leaves arguments with a PathCompleter alone when it expands unique
    prefixes at submission, because a path suggestion is advice, not a choice.
    Frequencies, payloads, and names of new things need the same treatment, so
    this subclass keeps that contract and replaces where suggestions come from.
    """

    def __init__(self, provider: Callable[[Any], Any]):
        """Wrap a sync or async function that takes a CompletionContext."""
        super().__init__()
        self.provider = provider

    async def __call__(self, context) -> list[CompletionItem]:
        """Return the provider's suggestions that match the partial word."""
        items = self.provider(context)
        items = await items if inspect.isawaitable(items) else items
        return matching(context.word, items)


def matching(word: str, items: Iterable[CompletionItem]) -> list[CompletionItem]:
    """Return items starting with word, ignoring case.

    ctui filters suggestions case-sensitively, so matches follow the case the user
    is typing: ask suggests ask_ook, and ASK suggests ASK_OOK.
    """
    results = []
    for item in items:
        if item.value.startswith(word):
            results.append(item)
        elif item.value.lower().startswith(word.lower()):
            value = item.value.lower()
            if not value.startswith(word):
                value = word + item.value[len(word) :]
            results.append(CompletionItem(value, item.help, item.display))
    return results


def measured(
    kind: type,
    show: Callable[[Any], str],
    presets: Callable[[Any], Iterable[tuple[str, str]]] | Iterable[tuple[str, str]],
) -> Suggestions:
    """Return suggestions for a number: how it is read, then common values.

    kind parses the text and show formats it, so typing 433.9 answers with its
    meaning in MHz before the command is sent. A small number without a unit is also
    offered with the next larger one, because 48 is rarely meant to be 48 baud.
    presets are (text, help) pairs or a function of the application that returns
    them.
    """

    def readings(word):
        """Yield what the typed text means, as it is and with a larger unit."""
        try:
            value = kind(word)
            yield CompletionItem(word, f"= {show(value)}")
            suffix = getattr(kind, "larger", "")
            if suffix and word[-1].isdigit() and 0 < value < 1000:
                yield CompletionItem(word + suffix, f"= {show(kind(word + suffix))}")
        except CommandValidationError:
            pass

    def provide(context):
        """Return the typed value's meaning followed by the presets."""
        pairs = presets(context.app) if callable(presets) else presets
        items = [CompletionItem(text, description) for text, description in pairs]
        known = {item.value for item in items}
        typed = readings(context.word) if context.word else ()
        return [item for item in typed if item.value not in known] + items

    return Suggestions(provide)


def switch(on: str, off: str) -> Callable[[Any], list[CompletionItem]]:
    """Return a completer for an on/off value with an explanation of each state."""

    def complete(context):
        """Suggest on and off, matching the partial word."""
        return matching(
            context.word, [CompletionItem("on", on), CompletionItem("off", off)]
        )

    return complete
