"""Commands that save, compare, and load complete radio settings."""

import sqlite3

from ctui import Argument, CommandError, CommandResult, CompletionItem, command
from tabulate import tabulate

from ctrfcat.controls import SettingControls
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import aligned
from ctrfcat.options import Encoding
from ctrfcat.payloads import Payload
from ctrfcat.profiles import (
    LAST_PROFILE,
    TEMPLATES,
    check_profile,
    compare_profiles,
    describe_profile,
    load_profile,
    profile_rows,
    profile_summary,
)
from ctrfcat.recording import NewCaptureName
from ctrfcat.registers import SIZE, WRITABLE_SIZE
from ctrfcat.settings import RadioSettings
from ctrfcat.suggestions import Suggestions


class NewConfigName(NewCaptureName):
    """A name for saved settings."""

    label = "config"


async def _saved(context) -> list[CompletionItem]:
    """Suggest saved settings with their frequency and modulation."""
    configs = await context.app.configs.list()
    return [
        CompletionItem(name, _describe(name, values))
        for name, values in configs.items()
    ]


async def _replaced(context) -> list[CompletionItem]:
    """Suggest existing names, saying that saving replaces them."""
    return [
        CompletionItem(item.value, f"Replace {item.help}")
        for item in await _saved(context)
    ]


def _describe(name: str, values) -> str:
    """Return what saved settings contain and where they come from."""
    if name == LAST_PROFILE:
        return f"{profile_summary(values)}, when the dongle was last stopped"
    template = values == TEMPLATES.get(name)
    return profile_summary(values) + (", template" if template else "")


SAVED = Argument("Name of saved settings", completer=Suggestions(_saved))


class ConfigCommands(SettingControls):
    """The radio config commands."""

    async def _current_profile(self) -> dict:
        """Read the dongle and return its settings as a profile."""

        def work(dongle: Dongle):
            """Read everything that a profile holds."""
            return dongle.snapshot(), dongle.getAmpMode()

        radio, amplifier = await self.operate(work)
        return describe_profile(radio, self.encoding, amplifier)

    @command(
        name="radio config save",
        arguments={
            "name": Argument(
                "Name such as garage-door", completer=Suggestions(_replaced)
            )
        },
    )
    async def radio_config_save(self, name: NewConfigName):
        """Save every radio, modem, and packet setting, replacing NAME.

        AES keys are not saved. project configs export writes all saved settings to
        a file.
        """
        profile = await self._current_profile()
        replaced = name in await self.configs.list()
        try:
            await self.configs.save(name, profile)
        except (sqlite3.Error, OSError) as error:
            raise CommandError(f"Cannot save the settings: {error}") from error
        return CommandResult.append(
            f"Config {'replaced' if replaced else 'saved'}: {name}, "
            f"{profile_summary(profile)}"
        )

    @command(name="radio config load", arguments={"name": SAVED})
    async def radio_config_load(self, name: str):
        """Write saved settings to the dongle.

        Everything is checked before the radio changes. Templates only contain named
        settings and leave others, such as the output power, as they are.
        """
        profile = await self.configs.get(name)
        check_profile(profile, self.connection.require().mhz)
        radio = await self.operate(load_profile, profile)
        if "endec" in profile:
            self.encoding = Encoding(profile["endec"])
        self.pane.refresh()
        text = f"Config loaded: {name}, {radio.summary}"
        return self.with_notes(text, radio.advice())

    @command(
        name="radio config list", result_title="Saved settings", record_history=False
    )
    async def radio_config_list(self):
        """List saved settings and templates in the active project."""
        rows = [
            (name, _describe(name, values))
            for name, values in (await self.configs.list()).items()
        ]
        return tabulate(rows, headers=("Name", "Settings"), disable_numparse=True)

    @command(
        name="radio config show",
        result_title="Saved settings",
        record_history=False,
        arguments={"name": SAVED},
    )
    async def radio_config_show(self, name: str):
        """Show what saved settings contain, without using them."""
        profile = await self.configs.get(name)
        if not isinstance(profile, dict):
            raise CommandError(f"Config {name} does not hold radio settings")
        rows = profile_rows(profile)
        if profile.get("registers"):
            rows += [
                ("Crystal", f"{profile.get('mhz')} MHz"),
                ("Registers", str(profile["registers"])),
            ]
        return aligned([("Name", name), *rows])

    @command(
        name="radio config diff",
        result_title="Differences",
        record_history=False,
        arguments={
            "name": SAVED,
            "other": Argument(
                "Settings to compare with; the dongle's if omitted",
                completer=Suggestions(_saved),
            ),
        },
    )
    async def radio_config_diff(self, name: str, other: str | None = None):
        """Show where saved settings differ from the dongle or from others."""
        first = await self.configs.get(name)
        second = await (self.configs.get(other) if other else self._current_profile())
        if not isinstance(first, dict) or not isinstance(second, dict):
            raise CommandError("Only radio settings can be compared")
        rows = compare_profiles(first, second)
        if not rows:
            return f"{name} and {other or 'the dongle'} do not differ."
        headers = ("Setting", name, other or "Dongle")
        return tabulate(rows, headers=headers, disable_numparse=True)

    @command(
        name="radio config delete",
        arguments={
            "name": SAVED,
            "confirm": Argument("Delete without asking", flags=("--confirm",)),
        },
    )
    async def radio_config_delete(self, name: str, confirm: bool = False):
        """Delete saved settings; templates return when the project is loaded."""
        await self.configs.get(name)
        if not await self.approve(f"Delete the saved settings {name}?", confirm):
            return CommandResult.rejected()
        await self.configs.delete(name)
        return CommandResult.append(f"Config deleted: {name}")

    @command(
        name="radio config raw",
        arguments={
            "data": Argument(f"{WRITABLE_SIZE} register bytes in hex; reads if omitted")
        },
    )
    async def radio_config_raw(self, data: Payload | None = None):
        """Read or write all radio registers at once, starting at 0xdf00.

        RfCat's getRadioConfig returns the same bytes, followed by 12 for the status
        registers, which are accepted but not written. The bytes only fit a chip
        with the same crystal.
        """
        if data is None:
            radio = await self.operate(Dongle.snapshot)
            return CommandResult.append(radio.configuration.hex())
        if len(data) not in (WRITABLE_SIZE, SIZE):
            raise CommandError(
                f"A radio configuration has {WRITABLE_SIZE} bytes, or {SIZE} with the "
                f"status registers, not {len(data)}"
            )

        def work(dongle: Dongle):
            """Write the configuration bytes and read them back."""
            dongle.restore(RadioSettings(data, dongle.mhz))
            dongle.before_lowball = None
            dongle.flush()
            return dongle.snapshot()

        radio = await self.operate(work)
        text = f"Registers written: {radio.summary}"
        return self.with_notes(text, radio.advice())
