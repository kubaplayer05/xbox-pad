# Xbox One pad without the Xbox dongle

Connects an Xbox One pad that has no Bluetooth (the kind that needs Microsoft's wireless adapter) in two ways:

- **[esp32](esp32)**: an ESP32-S3 board acts as the adapter. Plug it into USB, press the Xbox button on the pad, and
  the computer sees a wired Xbox 360 controller. No driver or program needed on Linux. This is the one to use.
- **[laptop](laptop)**: the fallback without extra hardware. The laptop's own Wi-Fi card talks to the pad. Linux only,
  tested with an Intel BE201. The internet stays on only if the router is on channel 1.

Both support all buttons, sticks, triggers and vibration. The motors in the triggers are not used.

This is an unofficial hobby project. It is not affiliated with or endorsed by Microsoft; Xbox is a trademark of the
Microsoft group of companies.

## What has been tested

One pad, one ESP32-S3 board (N16R8) and one Linux laptop. It works there for playing through Steam. Not tested: other
pads (Xbox Series, Elite), Windows and macOS, several pads at once, and pairing with the button on the board. Reports are
welcome.

## What the pad expects

The pad speaks its own protocol (GIP) inside ordinary 802.11 frames. Measured on one pad:

- **Beacon** every 102.4 ms with a Microsoft vendor element. One byte in it says whether pairing is open.
- **Pairing**: 2.9 ms after a beacon the pad sends a management frame of the reserved subtype 7 (`70 01`). The answer
  (`70 02 ...`) has to arrive within about 0.5 ms. Answers it did not ask for are ignored. The pad remembers the address.
- **Connecting**: an association request without authentication. The answer has to be just as fast, otherwise the pad
  drops the connection at once and tries again.
- **Starting**: the pad says nothing by itself. Ask it to identify itself (`04`), acknowledge the parts, then switch it
  on (`05`). In the other order no input arrives. Neither authentication nor encryption was needed.
- **Staying connected**: the pad sends something every 8 ms and needs a packet about every 100 ms (an LED command
  works). With one per second it leaves. A data frame without content makes it go silent for seconds.
- **Input** (`20`) comes only when something changes. Repeating the power-on makes the pad send its current state,
  so a lost button release cannot stay stuck.
- **Vibration** (`09`) lasts at most 2.55 s here and is renewed every second, so it stops if the adapter dies.

The link is therefore neither encrypted nor protected against someone nearby who imitates the pad or the adapter.

## Setting it up for another pad

Device addresses are not in the repository: copy `esp32/src/addresses.example.h` to `addresses.h` and
`laptop/pad.conf.example` to `pad.conf`.

## Radio rules

Both versions make a device send Wi-Fi beacons on channel 1 (2.4 GHz), which the pad needs to find it. You are
responsible for following the radio rules of your country. The code does not raise the transmit power and does not
change the channel limits of the Wi-Fi card.

## Licence and credits

[GPL-3.0-or-later](LICENSE).

The frame formats come from [xone](https://github.com/medusalix/xone) by Severin von Wnuck-Lipinski and its forks
(GPL-2.0-or-later). The rest was measured with the scripts in this repository.
