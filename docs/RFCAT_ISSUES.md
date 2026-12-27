# RfCat issues and workarounds

This file lists the defects found in RfCat while building ctrfcat (ControlThings
RFCat), how ctrfcat avoids each one, and what a fix could look like. It is meant for
deciding on a fork of RfCat and for reporting the issues to the upstream project.

## How this was checked

| Source | Version |
| --- | --- |
| rfcat from PyPI, which ctrfcat installs | 2.0.1 |
| [atlas0fd00m/rfcat](https://github.com/atlas0fd00m/rfcat) `master` | 3.0.1, commit `0618051` (2026-11-20), not on PyPI |

Locations such as `chipcon_nic.py:300 setFreq` name the line and its function in
commit `0618051`.

- **Library issues (L)** are in the Python package `rflib`. Unless an entry says
  otherwise, `tests/test_rfcat_issues.py` demonstrates it by running the unmodified
  library against ctrfcat's simulated dongle. The same tests ran against both
  versions.
- **Firmware issues (F)** come from reading the C source. The overview says which ones
  two YARD Stick Ones with build `r0606` have shown. The others have not been
  reproduced, and dongles may carry other firmware than this source. Confirm them on a
  dongle before changing or reporting anything.
- The list has not been compared with upstream's issue tracker.

*Impact* is high when normal use can hang the dongle or the program, or silently
gives a wrong result; medium when it needs particular settings; and low when it is
cosmetic or rare.

## Overview

### Library

| ID | Issue | Impact | 2.0.1 | master |
| --- | --- | --- | --- | --- |
| [L01](#l01) | A missing dongle blocks the program forever | High | yes | yes |
| [L02](#l02) | A dongle in use by another program is opened anyway | Medium | yes | yes |
| [L03](#l03) | A connection cannot be closed | Medium | yes | yes |
| [L04](#l04) | A dongle in bootloader mode ends Python | High | yes | yes |
| [L05](#l05) | Two dongles with the same USB address cannot be used | Medium | yes | yes |
| [L06](#l06) | Known chips are reported as unrecognized | Low | yes | yes |
| [L07](#l07) | The detected crystal frequency is not used | High | yes | yes |
| [L08](#l08) | A late reply answers the next command | High | yes | yes |
| [L09](#l09) | A failed USB packet is sent out of order | Medium | yes | yes |
| [L10](#l10) | `recvAll` prints a traceback when nothing arrived | Low | yes | yes |
| [L11](#l11) | USB reads are too short for large blocks | Medium | yes | yes |
| [L12](#l12) | Debug codes are mixed up | Low | yes | yes |
| [L13](#l13) | A failed part number request becomes −1 | Low | yes | yes |
| [L14](#l14) | `ep0Ping` reads memory instead of pinging | Low | yes | yes |
| [L15](#l15) | Wide filters keep the narrowband front end | High | yes | fixed |
| [L16](#l16) | The relative carrier threshold is always zero | Medium | yes | fixed |
| [L17](#l17) | The DC filter setting is inverted | High | yes | yes |
| [L18](#l18) | The frequency offset is a raw byte | Medium | yes | yes |
| [L19](#l19) | Adjusting the offset forgets the current one | Medium | yes | yes |
| [L20](#l20) | Frequencies are rounded down | Low | yes | yes |
| [L21](#l21) | The calculated deviation collapses | High | yes | yes |
| [L22](#l22) | The calculated filter ignores the deviation | Medium | yes | yes |
| [L23](#l23) | The packet format is misread in reports | Low | yes | yes |
| [L24](#l24) | Lowball level 2 has no carrier sense | Medium | yes | yes |
| [L25](#l25) | A second `lowballRestore` silently does nothing | Low | yes | yes |
| [L26](#l26) | Changing a register ends idle mode | Medium | yes | yes |
| [L27](#l27) | Transmit errors are only return values | High | yes | yes |
| [L28](#l28) | Slow packets exceed a fixed time limit | Medium | yes | yes |
| [L29](#l29) | Maximum power is wrong for 2.4 GHz chips | Medium | yes | yes |
| [L30](#l30) | `RFtestLong` sends a malformed command | Low | yes | yes |
| [L31](#l31) | The spectrum analyzer does not restore the radio | High | yes | yes |
| [L32](#l32) | Spectrum levels are 50 dB too high | High | yes | yes |
| [L33](#l33) | The spectrum analyzer rejects 2.4 GHz dongles | Medium | yes | partly fixed |
| [L34](#l34) | Hop periods become about one second | High | yes | mostly fixed |
| [L35](#l35) | The hop threshold includes the timer | Low | yes | yes |
| [L36](#l36) | `getFHSSstate` fails during a sweep | Low | yes | yes |
| [L37](#l37) | Captured packets cannot be saved | Medium | yes | fixed |
| [L38](#l38) | Whitening drops the last byte | High | yes | yes |
| [L39](#l39) | The Manchester search returns nothing | Medium | yes | yes |
| [L40](#l40) | Line codes fail on Python 3 | High | yes | partly fixed |
| [L41](#l41) | `wtfo` miscounts its input | Low | yes | yes |
| [L42](#l42) | Library functions print | Low | yes | yes |
| [L43](#l43) | Any frequency is accepted | Medium | yes | yes |

### Firmware

| ID | Issue | Impact | r0606 |
| --- | --- | --- | --- |
| [F01](#f01) | The repeat count of a transmission is ignored | High | yes |
| [F02](#f02) | A blocked transmission is reported as sent | High | yes |
| [F03](#f03) | A command during a packet restarts the packet, nested | High | yes |
| [F04](#f04) | Waiting for a radio state has no time limit | High | not tried |
| [F05](#f05) | A long transmission leaves packet settings changed | High | yes |
| [F06](#f06) | `CMD_POKE_REG` writes nothing | Low | yes |
| [F07](#f07) | `FHSS_SET_MAC_DATA` copies from a wrong address | High | not tried |
| [F08](#f08) | The length of the hop sequence cannot be changed | Medium | yes |
| [F09](#f09) | The next hop channel is looked up twice | Medium | yes |
| [F10](#f10) | `FHSS_XMIT` answers alike whether or not it sends | Medium | yes |
| [F11](#f11) | Hopping corrupts variable-length packets | High | not tried |
| [F12](#f12) | Starting synchronization can hang the dongle | High | not tried |
| [F13](#f13) | Only the low byte of the hop threshold is stored | Low | yes |
| [F14](#f14) | A sweep leaves six registers changed | Medium | yes |
| [F15](#f15) | Leaving large-block mode leaves the radio idle | Medium | yes |
| [F16](#f16) | Received status bytes are dropped | Medium | yes |
| [F17](#f17) | Blocks of 513 to 516 bytes do not fit | Low | not tried |
| [F18](#f18) | Host and firmware disagree about endless repeats | Low | not tried |
| [F19](#f19) | The beacon reads past its buffer | Low | not tried |
| [F20](#f20) | The hop timer handles USB inside an interrupt | High | yes |
| [F21](#f21) | `ep0GetAddr` returns flash memory | Low | yes |
| [F22](#f22) | Dongles share their USB serial number | Medium | yes |
| [F23](#f23) | Memory cannot be written over endpoint 0 | Medium | yes |
| [F24](#f24) | The reset commands do not reset | High | yes |
| [F25](#f25) | A new key or IV after a stream mode hangs the dongle | High | yes |
| [F26](#f26) | Only CBC encrypts correctly | High | yes |
| [F27](#f27) | An interrupted reception spoils the next packet | Medium | yes |
| [F28](#f28) | A dongle that joins a hopping network does not stay in step | High | yes |
| [F29](#f29) | After a packet, transmit mode does nothing | High | yes |
| [F30](#f30) | After some long frames, every packet has wrong content | High | yes |
| [F31](#f31) | A program that vanishes while packets arrive leaves a dongle that hangs | High | yes |
| [F32](#f32) | Parts of a long frame are sent with wrong content | High | yes |

## Suggestions for a fork or for reports

1. **Library fixes that need no new firmware** help every existing dongle. The most
   valuable are L07, L08, L15, L17, L21, L27, L31, L32, and L38, because they
   produce wrong results without an error. Most are changes of one to three lines.
2. **A library that can be embedded** needs L01 to L05: raise instead of retrying,
   exiting, or printing, and add `close()`. ctrfcat's `src/ctrfcat/dongle.py` is a
   working example with one reader thread instead of three threads.
3. **Firmware fixes** need new firmware on every dongle. F03, F04, F25, and F30 to
   F32 matter most, since they hang the dongle or send garbage, and F24, since a working reset
   would make that harmless; F01, F02, F05, and F29 come next, since they affect every
   transmission; F08, F20, and F28 decide whether hopping is usable at all.
4. **Features worth adding** to the firmware: RSSI, LQI, and the frequency error of
   each received packet (F16), and a command that sets the hop sequence length (F08).

RfCat uses a BSD license, so fixes can go upstream. `tests/test_rfcat_issues.py`
passes while a defect exists, so with inverted assertions it can serve a fork as
regression tests. For the same reason a failing test after an rfcat update means
that the workaround named below may be removed.

## Library issues

Workarounds named `Dongle.…` are in `src/ctrfcat/dongle.py`.

### Finding and opening a dongle

#### L01

**A missing dongle blocks the program forever.** `chipcon_usb.py:214 resetup`

`RfCat()` retries every second until a dongle appears. A program cannot offer a
choice, report the problem, or give up.

- Fix: raise after one attempt, and make waiting an option.
- ctrfcat: `Dongle.resetup` opens the chosen device once and raises.

#### L02

**A dongle in use by another program is opened anyway.** `chipcon_usb.py:164`

An error from `claimInterface` is dropped unless debugging is on. The program then
fails later, at every transfer, without naming the cause.

- Fix: let the error through.
- ctrfcat: `Dongle.resetup` reports it with advice about other programs and
  permissions.

#### L03

**A connection cannot be closed.** `chipcon_usb.py:77`

`USBDongle` starts three daemon threads that never end, and it has no `close`
method. The dongle stays claimed until Python exits, so a program cannot switch
dongles. After unplugging, the library reconnects by itself while other code still
uses it. `Thread.setDaemon` is also deprecated since Python 3.10. This is evident
from the code and has no test.

- Fix: add `close()` that ends the threads and releases the interface.
- ctrfcat: `Dongle.close`; one reader thread; a lost dongle is reported once and
  stays closed until the user starts it again.

#### L04

**A dongle in bootloader mode ends Python.** `chipcon_usb.py:46 getRfCatDevices`

Merely listing dongles calls `exit(0)` if one of them runs a bootloader.

- Fix: skip such devices, or return them with a marker.
- ctrfcat: `discovery.recognized` runs a copy of this function with a harmless
  `exit`, so hardware added by a later rfcat is still found. The dongle is listed
  with an explanation.

#### L05

**Two dongles with the same USB address cannot be used.** `chipcon_usb.py:156`

Addresses are unique per bus only. With two equal ones, `dongles.sort()` compares
device objects and raises `TypeError`, which L01 then retries forever. The index
also changes when a dongle is plugged in again.

- Fix: sort by bus and port number with a key function. A serial number alone isn't
  enough (F22).
- ctrfcat: `discovery.find_dongles` sorts by port, so an index still means the same
  dongle after it restarts. `dongle start` also accepts a serial number.

#### L06

**Known chips are reported as unrecognized.** `chipcon_usb.py:204 finish_setup`

`chipstr` is set to the chip's name and then always replaced by "unrecognized
dongle: 17".

- Fix: use the text only when the name is `None`.
- ctrfcat: `Dongle.resetup` keeps the name.

#### L07

**The detected crystal frequency is not used.** `chipcon_nic.py:106`

`self.mhz` is 26 for CC1110 and CC2510 dongles, but every method has its own
`mhz=24` default. Unless the caller passes `mhz=26` each time, such a dongle is
tuned 8 % too high: 433.92 MHz becomes 470.08 MHz. Data rate, deviation, filter, and
spacing are wrong by the same factor. The YARD Stick One has a 24 MHz crystal and is
not affected.

- Fix: default to `mhz=None` and use `self.mhz` then.
- ctrfcat: every setting in `settings.py` passes the detected frequency.

#### L13

**A failed part number request becomes −1.** `chipcon_usb.py:698 getPartNum`

The method prints a message and returns −1, which leaves `mhz` and the chip name
undefined.

- Fix: let the timeout through.
- ctrfcat: `Dongle.getPartNum` does so.

### USB transfers

#### L08

**A late reply answers the next command.** `chipcon_usb.py:605 send`

If a command times out and its reply arrives later, the reply stays queued. The
next command of the same kind gets that reply, the one after gets the previous one,
and so on until the program ends. Settings then appear to have old values.

- Fix: discard queued replies for the command before sending it.
- ctrfcat: `Dongle.send` does so.

#### L09

**A failed USB packet is sent out of order.** `chipcon_usb.py:250 _sendEP5`

After an error the packet returns to the front of the queue, but the loop continues
with the next packet of the same message. The firmware receives a mixed-up command.
With a missing dongle the retry never ends.

- Fix: stop at the first error and report it to the caller.
- ctrfcat: `Dongle.send` writes directly and raises.

#### L10

**`recvAll` prints a traceback when nothing arrived.** `chipcon_usb.py:578 recvAll`

For a command without messages it calls `len(None)`, prints the exception, and
returns `None` instead of an empty list.

- Fix: use an empty list as the default.
- ctrfcat: `Dongle.recvAll` returns a list for a command, and a dictionary otherwise.

#### L11

**USB reads are too short for large blocks.** `chipcon_usb.py:276 _recvEP5`

The library asks for 500 bytes, which is not a multiple of the 64-byte packet size.
libusb documents that the last packet then overflows and is lost. This should affect
received blocks and memory reads of 496 bytes and more. It follows from libusb's
documentation and was not reproduced.

- Fix: ask for 512 bytes.
- ctrfcat: `READ_SIZE = 512`.

#### L12

**Debug codes are mixed up.** `chipcon_usb.py:615 reprDebugCodes`, `:641
clearDebugCodes`

The error text is looked up with the position code, so it is wrong or `None`.
`clearDebugCodes` looks up its complete reply tuple and always returns `None`.

- Fix: use `codes[1]`, and unpack the reply.
- ctrfcat: `dongle codes` decodes both values itself.

#### L14

**`ep0Ping` reads memory instead of pinging.** `chipcon_usb.py:660 ep0Ping`

It uses request 2, which is `EP0_CMD_PEEKX`. The reply is `count` bytes of memory
starting at address `count`. The correct request 3 is in a comment above.

- Fix: use `EP0_CMD_PING0`.
- ctrfcat: `dongle ping --ep0` does, and compares the echo.

### Radio, modem, and packet settings

#### L15

**Wide filters keep the narrowband front end.** `chipcon_nic.py:716 setMdmChanBW`,
fixed on `master`

2.0.1 calculates the width in kHz and compares it with limits in Hz, so `FREND1`,
`TEST2`, and `TEST1` always get their values for narrow filters. Receivers with wide
filters lose sensitivity.

- Fix: release `master`'s correction.
- ctrfcat: `Dongle.setMdmChanBW` writes the three registers again.

#### L16

**The relative carrier threshold is always zero.** `chipcon_nic.py:265
setEnableCCA`, fixed on `master`

2.0.1 masks `relthresh` after shifting it, which leaves nothing. `setEnableCCA` also
starts from the last configuration it happened to read.

- Fix: release `master`'s correction, and read the configuration first.
- ctrfcat: `Dongle.setEnableCCA` does both. With the library's default of 1, noise
  then made a free channel look busy in about every fourth test with a YARD Stick One,
  with 0 in 6 to 14 of 100, and with `--absthresh 3` in at most 1 of 100. So
  `radio set cca` uses 0 for `relthresh`, which is what RfCat did in effect.

#### L17

**The DC filter setting is inverted.** `chipcon_nic.py:630 setEnableMdmDCFilter`

The register bit is named `DEM_DCFILT_OFF`. `setEnableMdmDCFilter(True)` sets it and
turns the filter off. `getEnableMdmDCFilter` returns the same bit, while
`reprModemConfig` interprets it correctly.

- Fix: invert the value in both methods. This changes behavior for programs that
  compensate for it.
- ctrfcat: `Dongle.setEnableMdmDCFilter` and `getEnableMdmDCFilter`.

#### L18

**The frequency offset is a raw byte.** `chipcon_nic.py:678 setFsOffset`

The method accepts `mhz` but writes its argument directly to `FSCTRL0`. Values in
hertz and negative values raise `ValueError`.

- Fix: convert from hertz with the crystal frequency, as `setFsIF` does.
- ctrfcat: `Dongle.setFsOffset` takes hertz; `radio get fsoffset` shows hertz.

#### L19

**Adjusting the offset forgets the current one.** `chipcon_nic.py:346
adjustFreqOffset`

The library adds up measurements in its own counter, which starts at zero. An offset
that was set by hand or restored is replaced instead of corrected.

The measurement itself is useless as well. The library reads it after a packet, but the
firmware restarts the receiver at the end of each packet, which clears the estimate and
then fills it with noise. On two dongles 3 kHz apart, it returned anything from −94 to
+90 kHz. While a signal lasts, the estimate is steady and right.

- Fix: start from `getFsOffset()`, and let the firmware save the estimate with each
  packet (F16).
- ctrfcat: `OffsetMeter` keeps reading the estimate until a packet has arrived, and uses
  what it read during the packet. `Dongle.adjustFreqOffset` adds that to the current
  offset.

#### L20

**Frequencies are rounded down.** `chipcon_nic.py:300 setFreq`

`int()` truncates, so the error reaches a full step of 366 Hz instead of half a step.

- Fix: use `round()`.
- ctrfcat: `Dongle.setFreq`.

#### L21

**The calculated deviation collapses.** `chipcon_nic.py:954 calculateMdmDeviatn`

The formulas between TI's recommended points omit the value at the start of each
range. Just above 2400 baud the result is close to 0 Hz instead of 5.1 kHz, which
raises `ValueError`; at 6000 baud it is 2 kHz; just above 38400 baud it is close to
0 Hz instead of 20 kHz.

- Fix: interpolate between (2400, 5100), (38400, 20000), and (250000, 129000).
- ctrfcat: `Dongle.calculateMdmDeviatn`.

#### L22

**The calculated filter ignores the deviation.** `chipcon_nic.py:972
calculatePktChanBW`

The needed width is taken as data rate plus crystal tolerance. FSK needs about data
rate plus twice the deviation, so wide FSK gets a filter that cuts off the signal.

- Fix: add twice the deviation for FSK modulations.
- ctrfcat: `Dongle.calculatePktChanBW`. `modem status` also warns when the filter is
  too narrow.

#### L23

**The packet format is misread in reports.** `chipcon_nic.py:1495
reprPacketConfig`

The field is at bits 5:4 of `PKTCTRL0`, but the report shifts by five bits.

- Fix: shift by four.
- ctrfcat: `registers.py` defines the field; `register get PKTCTRL0` decodes it.

#### L24

**Lowball level 2 has no carrier sense.** `chipcon_nic.py:1342 lowball`

The documentation of level 2 promises `SYNCM_CARRIER_15_of_16`. The code sets
`SYNCM_15_of_16`.

- Fix: correct the code or the documentation. Level 3 does use carrier sense, so the
  code is probably wrong.
- ctrfcat: keeps the behavior and describes level 2 as it works.

#### L25

**A second `lowballRestore` silently does nothing.** `chipcon_nic.py:1372
lowballRestore`

After the first call the saved configuration is empty, which the method does not
notice.

- Fix: raise when nothing is saved.
- ctrfcat: `Dongle.lowballRestore` raises. It also restores large-block mode.

#### L26

**Changing a register ends idle mode.** `chipcon_nic.py:174 strobeModeReturn`

`setRFRegister` promises to return to the previous state and passes that state on,
but `strobeModeReturn` ignores its argument and uses the last mode set with
`setMode…`. After `strobeModeIDLE()` any setting turns the receiver on again.

- Fix: use the argument when there is one.
- ctrfcat: describes strobes as momentary, and offers `radio set mode idle` for a
  lasting idle state.

#### L29

**Maximum power is wrong for 2.4 GHz chips.** `chipcon_nic.py:381 setMaxPower`

Above 900 MHz the method always uses `0xC0`. That is right for the CC1111, but on a
CC2511 the neighboring value `0xC1` in TI's table means −20 dBm, while the maximum of
+1 dBm is `0xFF`. This was checked against TI's datasheets SWRS033H and SWRS055G and
has no test.

- Fix: choose the value by chip.
- ctrfcat: `Dongle.setMaxPower` uses TI's table in `options.py`.

#### L43

**Any frequency is accepted.** `chipcon_nic.py setFreq`

The function writes 100 MHz or 1.5 GHz to a CC1111 without a message, although the
synthesizer cannot reach them. The user sees a radio that receives nothing. Above
6.144 GHz, it raises a `struct.error` about a `ubyte`.

- Fix: check the frequency against the chip's bands, and warn or raise.
- ctrfcat: refuses frequencies that do not fit into the register, and shows a note for
  those that TI does not specify for the chip. It does not refuse the latter, since
  dongles often work somewhat beyond the specified bands.

### Transmission and spectrum

#### L27

**Transmit errors are only return values.** `chipcon_nic.py:1112 RFxmit`, `:1128
RFxmitLong`

When a transmission is impossible or fails, the methods return a number and raise
nothing. Asking to repeat more than 255 bytes, for example, sends nothing at all.

- Fix: raise an exception.
- ctrfcat: `Dongle.transmit` and `Dongle.RFxmitLong` raise with a reason.

#### L28

**Slow packets exceed a fixed time limit.** `chipcon_nic.py:1112 RFxmit`

The firmware answers after the last bit was sent. The library waits ten seconds for
up to 255 bytes, but at 100 baud they take twenty. The timeout then leads to L08
and F03.

- Fix: calculate the limit from the length and the data rate.
- ctrfcat: `Dongle.transmit` allows twice the calculated time plus three seconds.

#### L30

**`RFtestLong` sends a malformed command.** `chipcon_nic.py:1173 RFtestLong`

The firmware expects a block count after the length. It takes the first data byte
instead, `B` in the default text, and tries to load 66 blocks.

- Fix: add the byte, or remove the method.
- ctrfcat: does not offer the method; `radio xmit` sends long frames.

#### L31

**The spectrum analyzer does not restore the radio.** `__init__.py:77 _doSpecAn`

The method keeps a reference to `self.radiocfg` as its backup. The following
`setFreq` and `setMdmChanSpc` change the same object, so the analyzer's frequency and
channel spacing remain afterwards.

- Fix: keep the bytes returned by `getRadioConfig()`.
- ctrfcat: `radio specan` restores a snapshot, which also covers F14.

#### L32

**Spectrum levels are 50 dB too high.** `ccspecan.py:75` and `:87`

The display calculates `(value ^ 0x80) / 2 - 88`, which equals `signed / 2 - 24`.
TI's datasheet gives `signed / 2 - 74`. This is arithmetic and has no test.

- Fix: subtract 138 instead of 88.
- ctrfcat: `settings.rssi_dbm` uses TI's formula everywhere.

#### L33

**The spectrum analyzer rejects 2.4 GHz dongles.** `__init__.py:19 MAX_FREQ`

The limit of 936 MHz applies to every chip, so CC2511 dongles can never use it. On
2.0.1 the error message itself fails with `TypeError`; `master` fixed only that.

- Fix: choose the limit by chip.
- ctrfcat: `radio specan` checks the range against the chip's bands.

### Hopping

#### L34

**Hop periods become about one second.** `chipcon_nic.py:1826 setMACperiod`

On 2.0.1 a division rounds every whole number below 1536 down to zero. The timer
value becomes 0, which the chip reads as 256, and the radio stays about one second on
each channel. `master` divides correctly, but periods below about 2 ms still become
zero.

- Fix: release `master`'s correction, and start the search at 1.
- ctrfcat: `Dongle.setMACperiod`; `hop set period` shows the period that results.

#### L35

**The hop threshold includes the timer.** `chipcon_nic.py:1893 getMACthreshold`

The reply holds two 16-bit fields, threshold and timer, which are read as one number.

- Fix: unpack `<HH`.
- ctrfcat: `hop status` reads the threshold from `getMACdata`.

#### L36

**`getFHSSstate` fails during a sweep.** `chipcon_nic.py:1905 getFHSSstate`

`FHSS_STATES` has no names for the firmware's states 6, 7, 0x40, and 0x41, so the
method raises `KeyError`.

- Fix: add the names.
- ctrfcat: reads the state from `getMACdata` and accepts unknown values.

### Files and bit tools

ctrfcat does not use `rflib.bits`. `src/ctrfcat/bits.py` replaces it and is tested
with published vectors.

#### L37

**Captured packets cannot be saved.** `chipcon_nic.py:77 savePkts`, fixed on
`master`

2.0.1 calls `file()`, which Python 3 does not have. Both versions also use pickle,
which can run code when a file from someone else is loaded.

- Fix: release `master`'s correction, or better, use a plain format.
- ctrfcat: stores captures in the project and exports JSON, CSV, and text.

#### L38

**Whitening drops the last byte.** `bits.py:135 whitenData`

The loop ends one byte early. The default seed `0xffff` is also wider than the
seven-bit register it fills.

- Fix: iterate over the complete input.
- ctrfcat: `bits.whiten`.

#### L39

**The Manchester search returns nothing.** `bits.py:664 findManchesterData`

The arguments of `manchester_decode` are swapped, an empty `except` hides the error,
and there is no `return`.

- Fix: correct the call and return the list.
- ctrfcat: `bits.find_manchester`.

#### L40

**Line codes fail on Python 3.** `bits.py:534` to `:662`, partly fixed on `master`

On 2.0.1 all four functions join `bytes` with a `str` and raise `TypeError`. On
`master` they run, but `biphase_mark_coding_encode` still returns only every second
byte, and for an odd number of bytes the last half byte is not shifted into place
because `obyte << 4` discards its result.

- Fix: append every byte, and use `obyte <<= 4`.
- ctrfcat: `bits.encode` and `bits.decode`.

#### L41

**`wtfo` miscounts its input.** `bits.py:13 wtfo`

It takes the length from its empty result list instead of the input. The value is not
used afterwards.

- Fix: remove the line.
- ctrfcat: `bits` commands show shifted and reversed data separately.

#### L42

**Library functions print.** `bits.py`, and many methods elsewhere

`strBitReverse`, `detectRepeatPatterns`, `findSyncWordDoubled`, and `findManchester`
write debugging output to the terminal. `ping`, `discover`, `scan`, `RFlisten`, and
`RFcapture` print their results instead of returning them, and most of them wait for
the Enter key on standard input. They cannot be used from another interface.

- Fix: return or yield results, and print only in the interactive tool.
- ctrfcat: reimplements these loops as jobs that any interface can stop.

## Firmware issues

Files are in `firmware/`.

### Transmitting and receiving

#### F01

**The repeat count of a transmission is ignored.** `appFHSSNIC.c:834`

`NIC_XMIT` reads the repeat count and then calls `transmit(&buf[6], len, 0, offset)`
with a literal zero. `RFxmit(data, repeat=10)` sends the data once.

- Fix: pass `repeat`. Check F18 and the infinite mode in `transmit` first, since that
  code then runs for the first time.
- ctrfcat: repeats on the computer. It sends fixed-length data as one continuous
  frame, and says how the repeats were sent.

#### F02

**A blocked transmission is reported as sent.** `cc1111rf.c:409`, `:426`

When clear-channel checks keep the radio from transmitting, `transmit` stores a debug
code and still returns 1.

- Fix: return an error, and make the library raise it.
- ctrfcat: `Dongle.transmit` clears the debug codes before and checks them after a
  packet whenever clear-channel checks are on.

#### F03

**A command during a packet restarts the packet, nested.** `cc1111rf.c:416`,
`chipcon_usb.c:1324`

`transmit` runs inside the handler of the USB command and calls `usbProcessEvents`
while it waits for the end of the packet. If another command arrives,
`usbProcessEvents` finds the buffer still in use and calls `processOUTEP5` for the old
command, which calls `transmit` again, and so on until the 8051's stack is full.
Control requests on endpoint 0 take another path and are safe.

This needs a command during a transmission, for example after L28's timeout, or when
a program is closed while it sends. On a YARD Stick One, setting the mode during a
packet of 250 bytes made the dongle disappear from USB and stop answering afterwards.
A reset of its USB port revived it.

- Fix: do not run `processOUTEP5` when `handleOUTEP5` returns −1, and do not process
  commands from inside a handler.
- ctrfcat: never sends a command before the previous packet is finished, also after a
  timeout and when it closes the dongle (`Dongle._settle`). A packet of up to 255 bytes
  therefore can't be stopped, since the only request that would be safe does nothing
  (F23). Long frames can, because the firmware accepts commands between their pieces.

#### F04

**Waiting for a radio state has no time limit.** `include/cc1111rf.h:104`,
`cc1111rf.c:91 TxMode`, `cc1111rf.c:220`

The `RFTX`, `RFRX`, and `RFOFF` macros loop until the radio reports the state.
`setModeTX()` with clear-channel checks on a busy channel therefore waits without
answering on USB. `transmit` also waits for the radio to leave transmit mode, which
in permanent transmit mode happens only for moments. The common sequence `setModeTX`,
`RFxmit`, `setModeIDLE` appears to work in practice, but depends on that.

- Fix: add a limit to each loop and report an error.
- ctrfcat: `Dongle.setModeTX` requires clear-channel checks to be off, and
  `Dongle.transmit` refuses while permanent transmit mode is on.

#### F05

**A long transmission leaves packet settings changed.** `appFHSSNIC.c:113
transmit_long`

`PKTLEN` keeps the length of the last part, and variable-length packets are switched
to fixed length. Nothing is received correctly afterwards. `transmit` restores
`PKTLEN`; `transmit_long` does not.

- Fix: save both registers and restore them after the last part.
- ctrfcat: `Dongle.RFxmitLong` restores them.

#### F14

**A sweep leaves six registers changed.** `appFHSSNIC.c:630`

Spectrum mode writes `PKTCTRL1`, `PKTCTRL0`, `FSCTRL1`, `FSCTRL0`, `MCSM0`, and
`AGCCTRL2`. Stopping it does not restore them, and the radio stays idle.

- Fix: save and restore them.
- ctrfcat: restores a snapshot of all registers and the previous mode.

#### F15

**Leaving large-block mode leaves the radio idle.** `appFHSSNIC.c:838`

`NIC_SET_RECV_LARGE` with zero calls `IdleMode` and does not return to receiving.
After `RFrecv(blocksize=0)` nothing is received until a mode is set.

- Fix: return to the previous mode.
- ctrfcat: `Dongle.set_blocksize` sets the mode again.

#### F16

**Received status bytes are dropped.** `appFHSSNIC.c:761`, `:764`

The radio can append RSSI, LQI, and the CRC result to each packet. The firmware
passes only the payload to the computer. The registers cannot replace them, because
they are overwritten as soon as reception continues. That is true for the frequency
estimate too (L19).

- Fix: deliver the two bytes and the estimate, for example with a new message type.
- ctrfcat: does not show signal quality per packet as if it were known. `--rssi`
  shows the channel level just after a packet and says so.

#### F17

**Blocks of 513 to 516 bytes do not fit.** `include/cc1111rf.h:13`

The receive buffer holds 512 bytes, while the library accepts block sizes up to 516
in `RFrecv`. The last bytes overwrite each other.

- Fix: limit the library to 512.
- ctrfcat: accepts up to 512.

#### F18

**Host and firmware disagree about endless repeats.** `cc1111rf.c:573`

The library documents 65535 as endless. The interrupt handler compares the 16-bit
counter with 255. F01 hides this today.

- Fix: compare with 65535.
- ctrfcat: repeats on the computer, and 65535 means until stopped.

#### F27

**An interrupted reception spoils the next packet.** `cc1111rf.c:433 startRX`, `:542`

Received bytes are counted until a packet is complete. When a setting is changed or a
packet is sent while another one arrives, the count stays as it is, and the next packet
is appended to the beginning of the lost one. Only `startRX` clears the count, and it
runs only on the way from idle to receive mode.

- Fix: clear the count whenever the radio starts to receive.
- ctrfcat: `Dongle.strobeModeReturn` goes through idle mode after each changed setting.
  `Dongle.transmit` does the same before a packet if another one is arriving.

#### F29

**After a packet, transmit mode does nothing.** `cc1111rf.c:91 TxMode`, `:612`

`TxMode` returns at once if `rf_status` says that the radio transmits. The interrupt that
sends each byte sets this value, but the end of a packet does not take it back. So the
first `setModeTX()` after a packet leaves the radio in receive mode, without an error,
until another packet arrives or another mode is set. On two YARD Stick Ones this happened
each time after a short packet, but not after frames of 256 bytes or more. Leaving transmit mode has the same effect about
half of the time.

Transmit mode is no plain carrier either, but packets of what is in memory, with
preamble and sync word. A receiver with the same settings hears them.

- Fix: compare with `MARCSTATE`, or restore `rf_status` when a packet ends.
- ctrfcat: `Dongle.setRfMode` goes through idle mode first.

#### F30

**After some long frames, every packet has wrong content.** `cc1111rf.c:214 transmit`,
`:614`

A long frame is sent from two buffers of 240 bytes in turn, and `rfTxCurBufIdx` says
which one is in use. Only `transmit_long` sets it back. `transmit` uses it too, so if a
long frame ended in the second buffer, every packet after it consists of what is in
memory behind it. That is the case after 256 to 480 bytes, 721 to 960 bytes, and so on.
The host is told that all is well. On two YARD Stick Ones no packet arrived after such a
frame, not even in the next session, until a frame of another size was sent.

- Fix: `rfTxCurBufIdx = 0` in `transmit`.
- ctrfcat: `Dongle._reset_buffers` does this in the chip's memory after each long frame
  and at the start. It looks for the only place where the variables fit, since the
  address depends on the build.

#### F32

**Parts of a long frame are sent with wrong content.** `appFHSSNIC.c:258 MAC_tx`,
`cc1111rf.c:614`

The firmware sends the first 240 bytes of a long frame while the host hands over the
rest in pieces. `MAC_tx` sometimes copies something other than the piece to the transmit
buffer, and tells the host that all is well. Between two YARD Stick Ones, these frames
arrived with wrong content, always from byte 240 or 480 on:

| Data rate | 300 bytes | 480 bytes | 512 bytes |
| --- | --- | --- | --- |
| 38400 baud | 0 of 744 | 0 of 744 | 5 of 744 |
| 100000 baud | 0 of 40 | 0 of 40 | 6 of 40 |
| 200000 baud | 38 of 40 | 0 of 40 | 8 of 40 |
| 250000 baud | 40 of 40 | 29 of 40 | 40 of 40 |

Longer frames have more pieces. About a quarter of those with 2000 bytes contained a
wrong piece at 38400 baud, according to the chip's memory.

The wrong bytes came from flash memory at 0x00F1 and 0x00A9, where the USB descriptors
are, or from the piece before. That suggests the cause: the transmit interrupt
calculates `rfTxCurBufIdx * rfTxBufferEnd`, whose second factor is 0x00F1, and the
compiler can keep the parameters of its multiplication and those of `memcpy` in the same
place. An interrupt just before `memcpy` then replaces the source address. This was not
checked in the compiled firmware.

- Fix: don't multiply in the interrupt, or turn interrupts off until `memcpy` has read
  its parameters.
- ctrfcat: `Dongle._correct_piece` reads each piece back and writes it again with
  `CMD_POKE` if it is wrong, which this doesn't affect. Afterwards, all of these frames
  arrived intact at up to 200000 baud. If the piece before it is over by then, the frame
  ends with an error. That never happened up to 175000 baud. At 200000 baud it did in 3
  of 10 frames of 2000 bytes, and at 250000 baud in nearly every long frame. ctrfcat
  can't correct frames that the dongle encrypts, nor those of firmware in which it
  doesn't find the buffers.

### Memory access

#### F06

**`CMD_POKE_REG` writes nothing.** `chipcon_usb.c:1075`

It uses `ep5.OUTbytesleft` as its length, which is already zero when the handler
runs. The reply looks like success. `CMD_POKE` works.

- Fix: use `OUTlen - 2`, or remove the command.
- ctrfcat: does not offer `pokeReg`; `memory poke` and `register set` cover it.

#### F23

**Memory cannot be written over endpoint 0.** `chipcon_usb.c:906`

`EP0_CMD_POKEX` copies the data as soon as the request arrives, but USB delivers the
data afterwards. `USBCNT0` is zero at that moment, so nothing is written. The first
request reports success; later ones may stall, because nobody collects their data.
`ep0Poke` was the only way to stop a transmission without breaking the firmware (F03).

- Fix: wait for the data stage before copying.
- ctrfcat: does not offer it. `memory poke` uses the ordinary command.

### Encryption

#### F25

**A new key or IV after a stream mode hangs the dongle.** `cc1111_aes.c:61`, `:120`

After one packet in CFB, OFB, or CTR, loading a key or an IV stops the firmware, at that
command or at the next packet. It then waits without a limit for the coprocessor and
answers neither commands nor a USB reset, so it has to be plugged in again. This
happened every time, in all 11 combinations tried. It did not happen after CBC or ECB,
nor without loading anything. These modes handle 32 bits at a time, so the likely cause
is a memory transfer that is still waiting for the rest of a 128-bit block.

- Fix: find out what the coprocessor expects, clear both DMA channels before each use,
  and limit the loops.
- ctrfcat: `Dongle.send` refuses to load a key or IV once such a mode was on, and
  suggests `dongle reset`. `aes off` keeps the mode's bits, so that a later session
  knows as well.

#### F26

**Only CBC encrypts correctly.** `cc1111_aes.c:114`

Packets from a YARD Stick One were compared with the output of OpenSSL, and exchanged
between two of them:

| Mode | First packet | Read by another RfCat |
| --- | --- | --- |
| CBC | correct; the next packet continues the chain | yes |
| CBC-MAC | correct | not applicable |
| ECB | correct, except for the last block, which is wrong in every packet | all but the last block |
| CFB, OFB, CTR | no block is correct | no |

For CBC-MAC the last block needs CBC mode. The test for that is
`mode & ENCCS_MODE_CBCMAC`, which is also true for ECB, CFB, and CTR, since these share
bits with it. In ECB mode the last block is therefore combined with the block before it,
and with a single block nothing is right. That does not explain OFB, for which
the test is false; it may have the same cause as F25.

- Fix: compare with `==`, and test the other modes against another implementation.
- ctrfcat: `aes set mode` shows a note for these modes.

### Frequency hopping

#### F07

**`FHSS_SET_MAC_DATA` copies from a wrong address.** `appFHSSNIC.c:1073`

`memcpy(&macdata, (__xdata u8*)*buf, …)` uses the first data byte as an address. The
hopping state is filled with unrelated memory.

- Fix: copy from `buf`.
- ctrfcat: does not offer `setMACdata`. `hop set state`, `period`, and `threshold` use
  the commands that work.

#### F08

**The length of the hop sequence cannot be changed.** `appFHSSNIC.c:1024`

`FHSS_SET_CHANNELS` sets `NumChannels`, but the timer steps through `NumChannelHops`
entries, which stays 83. With a list of 10 channels, the other 73 entries keep their
old channels. Only the broken F07 could change the number.

- Fix: set both values.
- ctrfcat: `Dongle.load_channels` changes the number in the chip's memory. It finds the
  place by comparing the memory with the reply to `FHSS_GET_MAC_DATA`. Without exactly
  one match, it repeats a short list until the table is full.

#### F09

**The next hop channel is looked up twice.** `appFHSSNIC.c:1041`

`MAC_getNextChannel` returns a channel, and `MAC_set_chanidx` uses it as a position in
the table. The radio is tuned to another channel than the reply says, except with the
default list. The position also wraps at 880 instead of at the end of the list.

- Fix: call `PHY_set_channel`, and wrap at `NumChannelHops`.
- ctrfcat: `Dongle.nextChannel` steps through the list itself.

#### F10

**`FHSS_XMIT` answers alike whether or not it sends.** `appFHSSNIC.c:989`

The reply is the length in every case: queued, too long, or dropped because both
places are taken. Queued packets are sent only in the states SYNCHED, SYNC_MASTER,
and SYNCINGMASTER; otherwise they wait without a hint. Packets that are left when
hopping stops are sent when it starts again. The pieces of a long frame use the same
memory, so they are sent then too. A long frame also leaves the two positions of the
queue different. The next packet then waits, without a hint, until another is queued.

- Fix: return distinct codes, and empty the queue when the timer stops.
- ctrfcat: `Dongle.FHSSxmit` checks the state and length first and reads the debug
  messages afterwards. `Dongle.setFHSSstate` empties the queue in the chip's memory
  before the timer starts.

#### F11

**Hopping corrupts variable-length packets.** `appFHSSNIC.c:502`

In variable-length mode the timer passes `transmit` a pointer to the stored length
byte together with a length. `transmit` then inserts another length byte. The packet
contains the length twice and lacks its last byte.

- Fix: always pass a pointer to the data.
- ctrfcat: `Dongle.FHSSxmit` refuses, and suggests a fixed length with the length
  byte as part of the data.

#### F12

**Starting synchronization can hang the dongle.** `appFHSSNIC.c:287 MAC_sync`

The function searches for a quiet channel without a time limit or an end of the
table. `(RSSI & 0x7f) < 0x60` removes the sign, so it treats levels from about −90 to
−74 dBm as busy and stronger signals as quiet. A slightly raised noise floor on every
channel is enough to loop forever without answering on USB. The cell ID is stored but
never compared.

- Fix: read RSSI as a signed value, end after one pass, and use or remove the ID.
- ctrfcat: `Dongle.mac_SyncCell` tunes to the current hop channel and sets the state
  SYNCHING, which has the same effect without the search. It offers no cell ID.

#### F13

**Only the low byte of the hop threshold is stored.** `appFHSSNIC.c:1061`

The library sends 32 bits, the field has 16, and the firmware copies one byte. A
threshold of 256 becomes 0.

- Fix: copy both bytes.
- ctrfcat: `hop set threshold` accepts 1 to 255.

#### F19

**The beacon reads past its buffer.** `appFHSSNIC.c:392`, `:468`

A 28-byte array is sent from index 1 with a length of 28.

- Fix: send 27 bytes, or enlarge the array.
- ctrfcat: not affected. The last byte of a beacon is undefined.

#### F20

**The hop timer handles USB inside an interrupt.** `appFHSSNIC.c:502`,
`cc1111rf.c:416`

The timer interrupt calls `transmit`, which calls `usbProcessEvents`. If the main loop
is handling USB at that moment, both work on the same buffers. Sending also takes 33 ms,
where the source says 25, and the length of the packet. If that is longer than a timer cycle, the timer loses
time, and nothing is left for the main loop.

YARD Stick Ones stopped answering four times: three times when a script asked them for
their state over and over while they sent beacons, and once when one was asked for a
register during a packet. `dongle reset --usb` made them work again twice. The other
times they had to be plugged in again.

- Fix: only mark the packet as due in the interrupt, and send it from the main loop.
- ctrfcat: shows a note when a cycle is too short for a packet, sends no command right
  after hopping starts, and stops hopping when it releases the dongle. `Dongle.FHSSxmit`
  waits for the firmware's message that the packet was sent. Beacons remain a risk.
  Either this message or the answer to the command can get lost when the timer sends at
  that moment, so one of them is enough, or an empty queue.

#### F28

**A dongle that joins a hopping network does not stay in step.**
`appFHSSNIC.c:660`, `:391`

A dongle in the state SYNCHING starts its timer when a packet arrives. It goes on from
the cycle in which its timer last stopped, so it changes channels up to a whole period
too early or too late. The rounds begin at different times too, and since they have 83
hops (F08), the channels stop matching at the end of a shorter list. Of 100 packets
between two YARD Stick Ones, 18 to 31 arrived with four channels, where 25 are chance.

Even when it starts in the right cycle, it is 34 ms late. `begin_hopping` assumes that
the beacon came at the beginning of a cycle, but the master waits 33 ms before it sends
one. So the master has changed channels before the packets in the last cycles of the
other dongle reach it. With 250 ms per channel, 10 of 20 arrived.

The master also begins on whatever channel the radio had. So one of its beacons goes
there, and one channel of the round gets none.

- Fix: set `rf_MAC_timer` and `curChanIdx` from the received beacon, subtract the delay
  in `begin_hopping`, and tune to the first channel there.
- ctrfcat: `Dongle.mac_SyncCell` stops the timer in the cycle of the beacons first,
  `Dongle.setFHSSstate` starts on a hop channel, and rounds are as long as the list.
  Before the first packet, `Dongle.FHSSxmit` moves the timer forward by the delay. With
  300 ms per channel, 560 of 560 packets then arrived, in both directions.

### USB

#### F21

**`ep0GetAddr` returns flash memory.** `appFHSSNIC.c:1187`, `chipcon_usb.c:865`

`setup_sendx_ep0((__xdata u8*)USBADDR, 40)` takes the value of the register for a
pointer. A dongle with the USB address 5 therefore sends 40 bytes of its flash memory
from address 5 on.

- Fix: send `&USBADDR`, and only 1 byte. The registers that follow it include flags
  that reading clears.
- ctrfcat: `dongle address` reads the register with `EP0_CMD_PEEKX`.

#### F22

**Dongles share their USB serial number.** `new_serial.py:11`, `chipcon_usb.c:1502`

The number is compiled into the firmware, so all dongles with one build have the same,
and the script that sets it no longer counts up. Programs can't tell two dongles apart
by it. The firmware also returns 16 bytes from `0x13f0` as a serial number. On two YARD
Stick Ones both were `d005d006d0078d828e838ff0ec0211d1`, which is program code of the
bootloader and not a number.

- Fix: give each dongle a number when its firmware is written, and build the string
  descriptor from that.
- ctrfcat: tells dongles apart by USB port. `dongle reset` reconnects to the one on
  the same port, and completion offers a serial number only when it is unique.
  `dongle status` shows the 16 bytes unless they are the ones above.

#### F24

**The reset commands do not reset.** `chipcon_usb.c:1162`, `:899`

Both write the watchdog's register, 0x80 for the ordinary command and 0x83 for the one
on endpoint 0, with comments that say it is enabled. The enable bit is 0x08, so the
watchdog stays off. `RESET()` reports success and nothing happens; `ep0Reset` ends with
a timeout.

- Fix: write 0x08 and 0x0B.
- ctrfcat: `Dongle.RESET` writes 0x08 into the register with `poke`. The chip restarts
  after a second and has its power-on settings. The dongle needs 2 to 14 seconds to come
  back, and in about 1 of 50 cases the computer did not recognize it until it was
  plugged in again. `dongle reset --usb` resets the USB port instead of the chip.

#### F31

**Waiting for the computer to read a message has no time limit.**
`chipcon_usb.c:139 txdata`

The loop that waits until the previous message was read counts down from
`TXDATA_MAX_WAIT`, but the check of the counter is commented out. A dongle in receive
mode sends every packet to the computer. When a program is killed or its terminal is
closed, nobody reads them, and the firmware waits inside `txdata` with two packets left.

It goes on as soon as the next program reads. In 9 of 9 tries, a YARD Stick One answered
after both packets were read. But if the next program sends a command first, the dongle
stops answering, which happened in each of three tries. Only `dongle reset --usb` or
plugging it in again helps then. While it waits, it doesn't even tell its manufacturer
and serial number.

- Fix: check the counter, and drop the message when the time is up.
- ctrfcat: sets idle mode when it stops the dongle, also after Ctrl-C. At the start,
  `Dongle.resetup` reads what is left before it sends anything. After that, the dongle
  answered in 54 of 54 tries.

## Limitations that shaped ctrfcat

These are design choices rather than defects.

- The Qt spectrum analyzer needs PySide2 on 2.0.1, which has no packages for Python
  3.11 and later; `master` moved to PySide6. ctrfcat draws the spectrum in the
  terminal.
- `makePktFLEN` accepts more than 255 bytes, but reception also needs
  `RFrecv(blocksize=…)`. ctrfcat's `packet set flen` does both.
- Setting a mode rewrites the lower half of `MCSM1`, so the radio's behavior after a
  packet cannot be changed permanently with a register.
- Without a sync word, the radio still wants a preamble if `PKTCTRL1` asks for one, and
  RfCat's default does. OOK remotes send none, so nothing arrives from them until
  `setPktPQT(0)`. ctrfcat shows a note for that combination.
- AES pads data to 16 bytes, and nothing marks the padding in a received packet.
- Only YARD Stick One firmware controls amplifiers; `setAmpMode` is accepted and has
  no effect elsewhere.
- `InverseCat` changes the signatures of `RFxmit` and `RFrecv`. ctrfcat's
  `packet set endec invert` replaces it.
