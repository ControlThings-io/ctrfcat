"""Read, change, and describe settings alike in the radio, modem, and packet groups."""

from collections.abc import Callable
from typing import Any

from ctui import CommandResult, CompletionItem

from ctrfcat.core import RadioApp
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import aligned, bullets
from ctrfcat.options import RadioMode
from ctrfcat.settings import SETTINGS, RadioSettings, Setting
from ctrfcat.suggestions import Choice, Option, matching
from ctrfcat.units import Quantity, format_baud, format_frequency, format_hertz

# Values that get and status show although no radio register holds them.
EXTRAS = {
    "radio": {
        "mode": ("Radio mode", "State the radio returns to after each operation"),
        "ampmode": ("Amplifier", "External amplifiers of the YARD Stick One"),
    },
    "packet": {
        "endec": ("Encoder", "Encoding that this computer adds and removes"),
    },
}


def setting_names(component: str) -> type[Choice]:
    """Return the type of a get command's argument: every setting of a component.

    Suggestions show the value each setting had when it was last read.
    """

    class SettingName(Choice):
        """A setting that can be read."""

        label = f"{component} setting"
        options = (
            *(
                Option(name, setting, setting.help)
                for name, setting in SETTINGS.items()
                if setting.component == component
            ),
            *(
                Option(name, None, text)
                for name, (_, text) in EXTRAS.get(component, {}).items()
            ),
        )

        @classmethod
        def complete(cls, context) -> list[CompletionItem]:
            """Suggest names together with their current values."""
            dongle = context.app.connection.dongle
            radio = dongle.settings if dongle else None
            items = []
            for option in cls.options:
                setting, text = option.value, option.help
                if radio and setting and setting.apply:
                    text = f"{setting.label}: {setting.show(radio)}"
                items.append(CompletionItem(option.name, text))
            return matching(context.word, items)

    SettingName.__name__ = "Setting"
    return SettingName


def _rounding(setting: Setting, value: Any, radio: RadioSettings) -> str:
    """Return a remark when the radio could only come close to a requested value."""
    if not isinstance(value, Quantity):
        return ""
    show = {"freq": format_frequency, "drate": format_baud}.get(
        setting.name, format_hertz
    )
    if show(value) == show(setting.read(radio)):
        return ""
    return f"  (nearest step to {show(value)})"


class SettingControls(RadioApp):
    """Operations on named settings for command groups to build on."""

    async def change(
        self, name: str, value: Any, apply: Callable | None = None
    ) -> CommandResult:
        """Apply a setting and report the value that the radio uses now.

        apply(dongle, value) replaces the setting's own function where a command has
        more options. Combinations that stop working because of the change are
        pointed out.
        """
        setting = SETTINGS[name]
        before = self.connection.require().settings

        def work(dongle: Dongle) -> RadioSettings:
            """Write the setting and read everything back."""
            (apply or setting.apply)(dongle, value)
            dongle.flush()
            return dongle.snapshot()

        after = await self.operate(work)
        text = f"{setting.label}: {setting.show(after)}"
        return CommandResult.append(
            text + _rounding(setting, value, after) + self.new_advice(before, after)
        )

    @staticmethod
    def new_advice(before: RadioSettings | None, after: RadioSettings) -> str:
        """Return problems that were not there before, each on its own line."""
        known = before.advice() if before else []
        notes = [note for note in after.advice() if note not in known]
        return "\n" + bullets(notes) if notes else ""

    async def extras(self, component: str) -> dict[str, str]:
        """Return the values of a component that are not radio registers."""
        if component == "packet":
            return {"endec": f"{self.encoding}  ({self.encoding.option.help})"}
        if component == "radio":
            mode = self.connection.require().mode
            amplifier = await self.operate(Dongle.getAmpMode)
            return {
                "mode": f"{RadioMode.named(mode)}  ({RadioMode.describe(mode)})",
                "ampmode": "on" if amplifier else "off",
            }
        return {}

    async def current(self, component: str, setting: Choice | None) -> CommandResult:
        """Return one freshly read value of a component, or all of them."""
        rows = await self.rows(component)
        if setting:
            label, text = rows[str(setting)]
            return CommandResult.append(f"{label}: {text}")
        return CommandResult.append(aligned(rows.values()))

    async def rows(self, component: str) -> dict[str, tuple[str, str]]:
        """Return label and text of every value in a component, by name."""
        radio = await self.operate(Dongle.snapshot)
        rows = {
            name: (setting.label, setting.show(radio))
            for name, setting in SETTINGS.items()
            if setting.component == component
        }
        for name, text in (await self.extras(component)).items():
            rows[name] = EXTRAS[component][name][0], text
        return rows

    async def report(self, *components: str) -> str:
        """Return complete sections for components, and what will not work."""
        sections = []
        for component in components:
            rows = aligned((await self.rows(component)).values(), "  ")
            sections.append(f"{component.title()}\n{rows}")
        dongle = self.connection.require()
        notes = dongle.settings.advice()
        if dongle.before_lowball:
            notes.append(
                "Lowball is active; radio lowball restore brings back the settings "
                "from before"
            )
        if notes:
            sections.append(bullets(notes))
        return "\n\n".join(sections)
