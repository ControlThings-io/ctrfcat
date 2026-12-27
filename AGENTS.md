# ctrfcat instructions

## Project context

Read [docs/STATUS.md](docs/STATUS.md) for current work and validation gaps. Read
[docs/DECISIONS.md](docs/DECISIONS.md) headings and the entries that matter for the
task; include D05–D07 for anything that touches the dongle. Entries marked *Chosen* were
not confirmed by the owner. Update these files alongside meaningful changes.

Use uv and the checked-in lockfile. Python 3.11 is the baseline; CI covers Python
3.11–3.14 on Linux x86-64 and ARM64, Windows, and macOS.

The name is `ctrfcat` in lowercase, short for ControlThings RFCat.

## Project constraints

**Never send a bulk command while a packet is on the air.** The firmware restarts the
packet, nested, until its stack is full (F03 in
[docs/RFCAT_ISSUES.md](docs/RFCAT_ISSUES.md)). `Dongle.send` waits for the end of the
packet; don't write to the endpoint in any other way. Read D07 before changing
`dongle.py`, `connection.py`, or `transmitting.py`.

ctrfcat was tested with two YARD Stick Ones on Linux, macOS, and Windows; STATUS.md says
how. Don't describe other behavior as proven when only the simulated dongle showed it.
Add what only hardware can show to `tests/hardware_test.py`, or to
[docs/HARDWARE_CHECKLIST.md](docs/HARDWARE_CHECKLIST.md) if it needs a person. When a
dongle behaves differently from the simulator, correct the simulator too.

rflib blocks and isn't thread-safe: run its calls through `connection.run` or
`operate`. Radio methods stay rflib's own unless it has a defect; then override the
method in `Dongle`, describe the defect in `docs/RFCAT_ISSUES.md`, and add a test for it
to `tests/test_rfcat_issues.py` that runs unmodified rflib.

Commands follow **component → action → value** (D01). Required RfCat parameters are
positional, and optional ones are flags with RfCat's names. `tests/test_syntax.py`
enforces this, and also that each argument has help and each suggestion an explanation.
Use `Choice` for finite options, and `Suggestions` or `measured` for open values, never
plain strings, because ctui would complete those on submission.

Transmit commands act at once. Only what never ends by itself, bootloader mode, and
deleting ask first, each with `--confirm` (D03).

Captures belong to the project they started in. Keep project changes refused while jobs
run, keep AES keys out of history, settings, and captures, and never let a failed write
stop the radio.

## Commands and verification

```bash
uv sync --locked --python 3.11
uv run ctrfcat
uv run --python 3.11 python -m unittest discover -s tests -v
uv run black --check src tests
uv run isort --check-only src tests
uv run pylint src/ctrfcat
uv lock --check
git diff --check
uv build
```

One test module runs with `-p`, such as
`python -m unittest discover -s tests -p "test_traffic.py"`. Modules don't depend on
each other, so they can run side by side.

Packaging and release changes also need isolated wheel and sdist smoke tests via
`tests/smoke_test.py`. Follow [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md). Publishing
requires release approval; pushing a version tag triggers publication.

`dongle start sim` works in every interface. `tests/support.py` runs commands without
one, and `SimulatedDongle.inject` puts a packet on the air. `tests/usb_bus.py` plugs
dongles into a simulated USB bus below the real pyusb, for everything about finding,
opening, and losing them.

CI runners stand still for a third of a second now and then. Let tests wait for what
they need to see, with `eventually`, `until`, or `begin_xmit` from `tests/support.py`,
and not for a fixed time. Quote paths with `typed`, since ctui drops the backslashes of
Windows paths otherwise.

With two dongles that can hear each other, `uv run python tests/hardware_test.py` checks
them over the air. It transmits, so ask before running it. Firmware that hangs may need
someone to plug the dongle in again.

To test another rflib, put its checkout first on `PYTHONPATH`. Failures in
`tests/test_rfcat_issues.py` then show which defects it has fixed.

Every line in a `text` block of README.md is run by `tests/test_docs.py`, in order and in
one session. Use `console` for output.

## Code map

Hardware, without ctui commands:

- `src/ctrfcat/dongle.py`: rflib's radio classes on our own USB transport, with every
  workaround for the library and the firmware.
- `src/ctrfcat/hopping.py`: the part of it that hops, which writes to the chip's memory.
- `src/ctrfcat/discovery.py`: USB search, dongle suggestions, and selection.
- `src/ctrfcat/connection.py`: the open dongle, its worker thread, and unplugging.
- `src/ctrfcat/simulator.py`: imitation of the firmware, a gate remote, and a sensor.
- `src/ctrfcat/settings.py`, `registers.py`: decoding, advice, limits, and bit fields.

Values and text:

- `src/ctrfcat/units.py`, `payloads.py`, `options.py`: what arguments accept.
- `src/ctrfcat/suggestions.py`: completion helpers.
- `src/ctrfcat/formatting.py`, `output.py`: packet tables, notes, and background output.
- `src/ctrfcat/bits.py`, `analysis.py`: decoding and statistics.

Services that command groups share:

- `src/ctrfcat/core.py`: `RadioApp` with dispatch, confirmation, status bar, transmit and
  receive, and shutdown.
- `src/ctrfcat/controls.py`: reading and changing named settings.
- `src/ctrfcat/jobs.py`, `receiving.py`, `transmitting.py`, `spectrum.py`: background
  jobs.
- `src/ctrfcat/recording.py`, `capture_files.py`, `profiles.py`: captures, files, and
  saved settings.
- `src/ctrfcat/resolution.py`, `component_help.py`: abbreviations and overview pages.

Command groups: `*_commands.py`, one class per component, assembled in `app.py`.
`explore_commands.py` holds discover, scan, and specan; `traffic_commands.py` holds
xmit, recv, listen, and capture. `rfcat_map.py` maps RfCat's methods to commands.
