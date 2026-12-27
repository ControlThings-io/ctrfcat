# Changelog

## [0.1.0] - unreleased

First version of ctrfcat, ControlThings RFCat.

### Added

- Terminal UI, web UI, and scriptable CLI for RfCat dongles, with shared commands,
  completion, and generated help.
- Commands for the functions of RfCat's `d` object: radio, modem, and packet settings,
  receiving, transmitting, lowball, discover, scan, spectrum, frequency hopping, AES,
  registers, and memory. `rfcat` finds the command for a method.
- Dongle suggestions with manufacturer, model, and USB port, and hints when a dongle
  can't be used. `--usb-id` starts hardware that RfCat doesn't know yet.
- Descriptions for every choice in completion, and notes about settings that don't
  work together.
- Background jobs for listening, capturing, searching, and repeated transmission,
  which end with `radio stop`, F8, a count, or a duration.
- A live spectrum in the terminal and the web UI.
- Captures of all traffic in the project, with statistics, checksum search, repeated
  frames of OOK remotes, export to JSON, CSV, and hex, import, and replay.
- Offline bit tools: line codes, whitening, sync words, repetitions, frames, checksums,
  pictures, and pulse widths.
- Saved radio settings with comparison, templates for common bands, and the settings of
  the last session.
- A simulated dongle with a gate remote and a sensor, for practice and tests.
- Workarounds for the defects in RfCat's library and firmware that are described in
  `docs/RFCAT_ISSUES.md`.

### Known limitations

- Tested with two YARD Stick Ones on Linux, macOS, and Windows. Other dongles are
  untested; see `docs/HARDWARE_CHECKLIST.md`.
- A single packet of up to 255 bytes can't be stopped before it ends.
- RfCat's firmware mixes up parts of frames of more than 255 bytes. ctrfcat corrects
  that, but above 175000 baud there may be no time for it, and the frame ends with an
  error. With AES on, wrong parts go unnoticed.
- RfCat's firmware may need `dongle reset` before it takes another AES key, and only its
  CBC and CBC-MAC modes work with other devices.
- RfCat's firmware can stop answering when it gets many commands while it hops. Plugging
  the dongle in again helps, and sometimes `dongle reset --usb`.
- RfCat's firmware doesn't deliver signal strength for each packet. `--rssi` shows the
  channel level just after it.
