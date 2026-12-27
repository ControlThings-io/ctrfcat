# ControlThings RFCat

A radio research tool for penetration testers. ctrfcat brings the interactive
research shell of [RfCat](https://github.com/atlas0fd00m/rfcat) to a terminal and
web UI, for exploring proprietary protocols with a
[YARD Stick One](https://greatscottgadgets.com/yardstickone/) or any other RfCat
dongle. It's built with [ctui](https://github.com/ControlThings-io/ctui).

Features in 0.1.0:

- Terminal UI, web UI, and scriptable CLI
- The functions of RfCat's `d` object as commands: radio, modem, and packet
  settings, receiving and transmitting, lowball and discover modes, frequency
  hopping, AES, registers, and chip memory
- Completion for dongles, settings, and values, with an explanation of each choice
- Live packets, frequency scans, and a spectrum in the terminal, which keep running
  while you work
- Notes about settings that don't work together, and values as the radio really
  uses them
- Captures of everything received and sent, with statistics, export, and replay
- Bit tools for line codes, whitening, sync words, checksums, and repeated frames
- Saved radio settings, and projects with their own captures and command history
- A simulated dongle for practice and for testing scripts
- Workarounds for more than 40 defects in RfCat 2.0.1, each described in
  [RfCat issues](docs/RFCAT_ISSUES.md)

ctrfcat was tested with two YARD Stick Ones on Linux and macOS. Windows and other
dongles are untested. RfCat's firmware can lock up while it hops, though this became
rare. [Project status](docs/STATUS.md) has the details.

## Installation

Requires Python 3.11 or newer. Until 0.1.0 is published, use the
[checkout setup](#development-and-validation).

Install from PyPI:

```bash
pip3 install ctrfcat
```

Or better yet, use `uv` to install it in an isolated environment:

```bash
uv tool install ctrfcat
```

Just trying it out? Run it with `uvx`:

```bash
uvx ctrfcat
```

The dongle needs RfCat firmware, which a YARD Stick One comes with. What else is
needed depends on the system:

| System | Preparation |
| --- | --- |
| Linux | libusb 1.0 (`apt install libusb-1.0-0`) and [permission to use the dongle](#linux-permissions) |
| macOS | None |
| Windows | None for a YARD Stick One, which asks Windows for the WinUSB driver itself. If `dongle discover` says that the driver is missing, install it with [Zadig](https://zadig.akeo.ie/) |

### Linux permissions

Only root may use the dongle until a udev rule allows it for others. This one covers
the dongles that RfCat supports:

```bash
sudo tee /etc/udev/rules.d/70-rfcat.rules > /dev/null <<'EOF'
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="605b|6048|6047|ecc1", MODE="0660", GROUP="dialout", TAG+="uaccess"
SUBSYSTEM=="usb", ATTR{idVendor}=="0451", ATTR{idProduct}=="4715", MODE="0660", GROUP="dialout", TAG+="uaccess"
EOF
sudo udevadm control --reload-rules
```

Then plug the dongle in again. The rule lets in whoever is logged in at the computer.
If you work over SSH, add your account to the `dialout` group. The rules file that
comes with RfCat works too.

## First steps

Run `ctrfcat` for the terminal UI or `ctrfcat --web` for the web UI. Web mode prints
a local URL with a session token; open that URL in your browser. Use `ctrfcat --help`
for startup options, including web port and TLS settings.

Connect a dongle, tell it what to receive, and listen:

```text
dongle start
radio set freq 433.92M
modem set modulation ASK_OOK
modem set drate 4.8k
modem set syncmode CARRIER
packet set pqt 0
packet set flen 60
radio listen
```

`radio stop` or F8 ends it. No dongle at hand? `dongle start sim` starts a simulated
one with two transmitters nearby: a gate remote on 433.92 MHz (OOK, 2400 baud) and a
sensor on 915 MHz (GFSK, 38.4 kBd, sync word D391). Everything below works with it.

Both UIs offer completion, generated help, and unique command prefixes. Commands
belong to these components:

| Component | What it does |
| --- | --- |
| `dongle` | Find, start, and inspect the hardware |
| `radio` | Tune, listen, transmit, and explore |
| `modem` | Set modulation, data rate, and sync word |
| `packet` | Set packet length, checks, and encoding |
| `capture` | Review and reuse recorded traffic |
| `bits` | Decode payloads without the radio |
| `hop` | Change channels on a fixed schedule |
| `aes` | Encrypt and decrypt packets in the radio |
| `register`, `memory` | Read and write the chip directly |
| `rfcat` | Find the command for a method of RfCat's `d` object |

Enter a component's name for a short overview with examples, or `help` with a command
for its arguments and choices, such as `help radio xmit`.

## Coming from RfCat

Commands follow **component → action → value**. A method's required parameters come
in the same order, and optional ones are named flags with RfCat's own names:

| RfCat | ctrfcat |
| --- | --- |
| `d.setFreq(433920000)` | `radio set freq 433920000` |
| `d.setMdmModulation(MOD_ASK_OOK)` | `modem set modulation ASK_OOK` |
| `d.setMdmDRate(4800)` | `modem set drate 4800` |
| `d.makePktFLEN(250)` | `packet set flen 250` |
| `d.lowball(1)` | `radio lowball 1` |
| `d.RFxmit(b'HALLO', repeat=9)` | `radio xmit 48414c4c4f --repeat 9` |
| `d.RFrecv(timeout=5000)` | `radio recv --timeout 5000` |
| `d.RFlisten()` | `radio listen` |
| `d.discover(lowball=0)` | `radio discover --lowball 0` |
| `d.specan(433920000)` | `radio specan --centfreq 433920000` |
| `print(d.reprRadioConfig())` | `radio status` |

`rfcat` finds the command for any other method, and says which ones are left out and
why:

```text
rfcat setMdmSyncMode
rfcat
```

## Connecting a dongle

```text
dongle discover
dongle status
dongle ping
dongle log
dongle stop
dongle start
```

`dongle start` takes the first dongle. With several, name one by its index; completion
lists what is plugged in, with manufacturer, model, and USB port. It also says when a
dongle can't be used, such as without USB permission or in bootloader mode. Indexes
follow the USB ports, so `dongle start 1` means the same dongle until you plug it in
elsewhere. A serial number works too if it is unique, but dongles with the same
firmware build usually share one.

ctrfcat works with every dongle that the installed RfCat release knows, so new
hardware arrives with a new RfCat. For a dongle that RfCat doesn't know, give its USB
ID: `dongle start --usb-id 1d50:1234`. Ranges and power levels follow the chip and
crystal that the firmware reports. CC1110, CC1111, CC2510, and CC2511 are supported.

Starting doesn't change the radio's settings, and stopping leaves them in the dongle.
`dongle reset` restarts the chip with the firmware's defaults, which takes a few
seconds; if the dongle doesn't come back, plug it in again. When the firmware doesn't
answer, `dongle start --safe` sends nothing at first, and `dongle reset --usb` often
brings it back.

## Radio settings

```text
radio set freq 433.92M
radio set power 0x60
modem set modulation 2FSK
modem set drate 38.4k
modem set deviatn 20k
modem set chanbw 100k
modem set syncword 2DD4
modem set syncmode 15_of_16
packet set vlen 60
packet set crc on
radio status
```

Frequencies can be written as `433.92M`, `433920000`, or just `433.92`. Data rates and
bandwidths take `k`, times take `ms`, `s`, or `m`, and numbers can be hexadecimal.
Choices ignore case and accept RfCat's constant names, such as `MOD_ASK_OOK`.

The radio only knows certain values. ctrfcat shows the one it uses, and refuses what
the chip can't do with the possible range:

```console
ctrfcat> modem set drate 4800
Data rate: 4.795 kBd  (208.5 us per symbol)
```

A note appears when a setting doesn't fit the others: a deviation too small for the
data rate, a sync word that isn't checked, or a frequency outside the chip's
specification. The notes are advice; the setting is in place anyway. `radio status`
shows them all, `modem status` and `packet status` show a part, and
`radio get SETTING` and its counterparts read single values.

`modem calculate chanbw` and `modem calculate deviatn` choose values that fit the data
rate. `radio preset` loads one of RfCat's built-in setups.

## Receiving

```text
radio set freq 915M
modem set modulation GFSK
modem set drate 38.4k
modem set syncword D391
modem set syncmode 15_of_16
packet set vlen 60
packet set crc on
radio listen --count 4
radio capture sensor --count 6
```

```console
   #  Time (UTC)       +ms  Dir  Len  Data
   1  02:19:39.143          rx     8  21071000010885c6  |!.......|
   2  02:19:39.294     151  rx     8  21071000020885c7  |!.......|
   3  02:19:39.446     151  rx     8  21071000030885c8  |!.......|
```

`radio listen` and `radio capture NAME` do the same; `capture` lets you choose the
name of the recording. Both take these options:

- `--count` and `--duration` end them on their own
- `--unique` shows each payload only once
- `--view bits` or `--view pulses` shows binary digits, or high and low durations
- `--rssi` adds the level on the channel just after each packet

They run in the background. You can change settings, transmit, or look at captures
meanwhile, and what arrives is still shown and recorded. `radio stop` or F8 ends them.

`radio recv` waits for a single packet until its `--timeout` or F8. `radio dump` shows
packets until the channel is quiet. `radio adjust fsoffset` waits for the next packet
and corrects the frequency by the error that the radio measures on it.

## Unknown signals

Find out where something is sent, then how:

```text
radio specan --centfreq 915M --count 100 --duration 5
radio scan --basefreq 914M --inc 500k --count 5 --delaysec 0.5 --passes 1
radio set freq 915M
radio discover --syncwords --count 2
```

`radio specan` draws a live spectrum. It shows strong and frequent signals quickly.
`radio scan` stays on each frequency for a while instead, which also catches a sensor
that transmits once a minute, and ranks the frequencies at the end.

`radio discover` turns the radio's filters off and looks for structure. `--syncwords`
collects possible sync words after each preamble:

```console
Possible sync words, most likely first:
  Word  Packets  Twice  Bits              Known use
  D391        2      -  1101001110010001  TI's default for CC11xx chips
  A722        2      -  1010011100100010
```

`--match`, `--search`, and `--regexp` look for known sync words, for bytes at any bit
position, or for an expression. `radio lowball` turns the filters off until
`radio lowball restore`, for work with the other commands.

The spectrum, scan, and discover commands put the radio's settings back when they end.

## Transmitting

```text
radio xmit text:HALLO
radio xmit de:ad:be:ef --repeat 5
radio xmit bits:1110100010001110 --repeat 9 --gap 25
radio testtx --count 3
```

Payloads are hex, with or without separators, `text:` with characters, or `bits:` with
binary digits. Completion offers recently received and sent packets.

Transmitting starts at once, without a question. Only what would never end asks
first: `radio xmit --repeat 65535`, `radio testtx` without `--count`, and the
continuous carrier of `radio set mode tx`. In scripts, add `--confirm`. `radio stop`
or F8 ends any transmission, and drops what was still waiting to be sent. RfCat's
firmware can't cut a single packet short, so at low data rates that takes until the
packet has ended.

Which frequencies, power levels, and duty cycles are allowed depends on where you are.
Use an attenuator or a shielded box when in doubt.

## Captures

Everything received by a listen, capture, discover, or scan command becomes a capture
in the current project, together with what you send meanwhile. Other packets from
`radio xmit` and `radio recv` collect in captures named `traffic`.

```text
capture list
capture show sensor
capture stats sensor
capture export sensor sensor.json
capture replay sensor --packets 1-3
```

`capture stats` compares the packets: intervals, lengths, frequent payloads, which
bytes change and how, and checksums that fit all of them.

```console
Bytes of the 6 packets with 8 bytes
      0-3  constant  21071000
        4  counts up
      5-6  constant  0885
        7  counts up

Possible checksum, the same for every payload
  sum of bytes
```

OOK remotes often have no usable sync word, so recorded packets begin anywhere in a
frame. For those, `capture stats` finds the frames that repeat, and the code when it's
made of long and short pulses:

```console
Repeated frames, with pauses of 62 or more zeros between them
     12x  194 bits: c0fcc0fcfcfcc0c0fcc0c0fcfcc0fcc0c0c0fcfcc0c0c0fcc0
          pulse widths: 0101110010011010001100010
```

`capture replay` transmits packets with their original timing. `--tune` first loads the
settings they were received with, except for the output power. Exports are `.json` with
everything, `.csv` for spreadsheets, or `.txt` with hex lines; `capture import` reads
JSON and hex lines back. On Windows, type paths with forward slashes or put them in
quotes, because commands drop unquoted backslashes.

## Decoding payloads

The `bits` commands need no dongle. Each result is offered as the first suggestion for
the next command, so steps can follow each other:

```text
bits show aaaa2dd4
bits decode 66999969 manchester
bits frames e8880000e8880000e888
bits syncwords aaaaaaaa2dd40102
bits checksum 21071000010885c6,21071000020885c7
bits whiten ffe11d9a
bits picture 5a5a5a5a --width 16
```

There are also `encode`, `invert`, `reverse`, `shift`, `xor`, `section`, `repeats`,
`manchester`, and `pulses`. `packet set endec` applies an encoding to all packets that
you send and see. Captures keep the bytes as they were on the air.

## Saved settings

Keep the complete radio configuration under a name:

```text
radio config save sensor
radio config list
radio config load ook-433
radio config diff sensor
radio config load sensor
```

New projects contain starting points for common bands: `ook-315`, `ook-433`,
`fsk-868`, and `fsk-915`. The configuration `last` holds the settings from when the
dongle was last stopped or unplugged. `radio config raw` reads and writes all registers
as one hex string, like RfCat's `getRadioConfig` and `setRadioConfig`.

## Encryption, hopping, and the chip

```text
aes set key 000102030405060708090a0b0c0d0e0f
aes set iv 00000000000000000000000000000000
aes set mode CBC
aes off
hop set channels 1,5,9,13
hop start
hop stop
register get MDMCFG2
register list
memory peek 0xdf00 --bytecount 16
```

AES runs in the radio. Keys stay out of the command history, saved settings, and
captures. Set the key and the IV before the mode: after CFB, OFB, or CTR, the firmware
takes another one only after `dongle reset`. Only CBC and CBC-MAC follow the standard,
and other devices can't read what RfCat's firmware does in the other modes.

Hopping changes channels on the dongle's timer, in steps of `modem set chanspc` above
`radio set freq`. To let two dongles hop together, give both the same settings,
`packet set flen 28`, and `hop set period 300`. Enter `hop sync` on one, then
`hop set state SYNCINGMASTER` on the other. `hop get state` on the first shows SYNCHED
once it has heard the other. After that, `hop xmit` works in both directions.

`register get` explains each bit field. `register set`, `register setbits`, and
`memory poke` write directly to the chip; a wrong address can stop the firmware until
the dongle is plugged in again.

## Result popups

In the terminal and web UI, lists and status reports open as scrollable popups:
status commands, `dongle discover`, `dongle log`, `register list`, and `radio config`
with `list`, `show`, and `diff`. Dismiss the popup to submit the next command; what
runs in the background goes on. Changed settings, packets, and analysis stay in the
main output. On the command line, everything is plain text.

## Command-line execution

Use the same commands without opening a UI:

```bash
ctrfcat -c 'dongle start' -c 'radio config load ook-433' \
  -c 'radio capture gate --duration 30' -c 'capture stats gate'
ctrfcat -f commands.txt
```

Repeat `-c`/`--command` and `-f`/`--file` in the order you want them run. Quote each
complete command at the shell. Files take one command per line; blank lines and lines
beginning with `#` are ignored. Commands run one after another and stop at the first
error. A command waits for `radio listen` and the like to end, so give them a
`--count` or `--duration`, or end them with Ctrl-C, which also ends the run. The
captured packets are saved either way.

Exit codes are 0 for success, 2 for command errors and for a dongle that got lost, 1
for unexpected failures, and 130 for Ctrl-C.

## Projects

Projects keep captures, saved settings, and command history in ctui's user data
directory under `io.controlthings.ctrfcat`:

```text
radio stop
project
project create garage-door
project load default
project history export commands.txt
project export default.ctui-project
```

Stop running captures before you change projects. The dongle stays connected. An
exported project is one file with everything in it, for another computer or a
colleague.

## Development and validation

From a repository checkout:

```bash
uv sync --locked --python 3.11
uv run ctrfcat
```

Run the checks with:

```bash
uv run --python 3.11 python -m unittest discover -s tests -v
uv run black --check src tests
uv run isort --check-only src tests
uv run pylint src/ctrfcat
uv lock --check
git diff --check
uv build
```

Tests use temporary projects and the simulated dongle, which runs RfCat's own driver
code against an imitation of the firmware. They need no hardware and no radio.

Use the [release checklist](RELEASE_CHECKLIST.md) for the platform matrix, isolated
wheel and sdist checks, and the publishing procedure, and the
[hardware checklist](docs/HARDWARE_CHECKLIST.md) for what only a real dongle can show.
[CHANGELOG.md](CHANGELOG.md) covers user-facing changes,
[project status](docs/STATUS.md) tracks current work and validation gaps, and
[decisions](docs/DECISIONS.md) explains design choices.
[RfCat issues](docs/RFCAT_ISSUES.md) describes each defect found in rflib and the
firmware together with the workaround, for a fork or for reports to the RfCat project.

## License

Copyright Justin Searle. Licensed under the GNU General Public License,
version 3 or later. See [LICENSE](LICENSE).
